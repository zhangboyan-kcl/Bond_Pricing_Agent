"""Terminal and UI entry points share this Tool Calling loop."""
from dataclasses import dataclass
import json
import re

from bond_pricing.schema import InputError, integer, load_json, string

from .events import redact, sources
from .model import MockClient, ModelError, ModelTurn, TOKEN_FIELDS, environment_limit, usable_usage
from .planner import scenario_deltas, task_for
from .prompt import SYSTEM
from .report import FOCUS, MISSING, check_pricing, report, verified_missing
from .tools import Tools

CALL_ID = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")
FUNCTION_NAME = re.compile(r"[a-z][a-z0-9_]{0,63}\Z")


@dataclass(frozen=True)
class Limits:
    max_rounds: int = 10
    max_tools: int = 24

    def __post_init__(self):
        integer(self.max_rounds, "max_rounds", 1, 30)
        integer(self.max_tools, "max_tools", 1, 60)

    @classmethod
    def from_env(cls):
        return cls(environment_limit("BOND_LLM_MAX_ROUNDS", 10), environment_limit("BOND_LLM_MAX_TOOLS", 24))


def usage_update(usage, reported):
    if not usable_usage(reported):
        usage["unreported_rounds"] += 1
        return
    usage["reported_rounds"] += 1
    for key in TOKEN_FIELDS:
        usage[key] = (usage[key] or 0) + reported[key]


def final_interpretation(content):
    if not isinstance(content, str) or len(content) > 8000:
        raise ModelError("模型结束响应缺少约定的报告字段")
    text = content.strip()
    if text.startswith("```") and text.endswith("```"):
        text = text.partition("\n")[2][:-3].strip()
    try:
        fields = load_json(text)
    except InputError:
        raise ModelError("模型结束响应须为 JSON 格式") from None
    if not isinstance(fields, dict) or set(fields) - {"focus", "missing"}:
        raise ModelError("模型结束响应包含未定义字段")
    interpretation = {}
    for key, choices in (("focus", FOCUS), ("missing", MISSING)):
        values = fields.get(key, [])
        if not isinstance(values, list) or len(values) > len(choices) or any(
            not isinstance(value, str) or value not in choices for value in values
        ):
            raise ModelError("模型结束响应未提供有效的关注点或缺失项")
        interpretation[key] = list(dict.fromkeys(values))
    return interpretation


def tool_batch(raw, seen, remaining):
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ModelError("模型工具调用字段格式无效")
    if len(raw) > remaining:
        raise ModelError("达到工具调用次数上限，本批工具未执行")
    batch = []
    for call in raw:
        try:
            if call["type"] != "function":
                raise ValueError
            call_id, name, args = call["id"], call["function"]["name"], call["function"]["arguments"]
            if not CALL_ID.fullmatch(call_id) or not FUNCTION_NAME.fullmatch(name) or not isinstance(args, str):
                raise ValueError
            if call_id in seen:
                raise ValueError
        except (KeyError, TypeError, ValueError):
            raise ModelError("模型工具调用格式无效或调用 ID 重复") from None
        seen.add(call_id)
        batch.append((call_id, name, args))
    return batch


class Agent:
    def __init__(self, engine, library=None, limits=None):
        self.engine = engine
        self.library = library
        self.limits = limits or Limits()

    def run(self, task, *, mode="offline", client=None):
        query = redact(string(task, "task"))
        mode = string(mode, "mode", ("offline", "mock", "llm"))
        tools = Tools(self.engine, self.library)
        outcome = {
            "mode": mode, "provider": None, "model": None, "task": query, "data_type": self.engine.data_type,
            "bond_id": self.engine.target.bond_id, "as_of": self.engine.as_of.isoformat(), "intent": None,
            "status": "completed", "error": None, "model_turns": 0, "api_requests": 0,
            "http_responses": 0, "http_successes": 0,
            "usage": {**dict.fromkeys(TOKEN_FIELDS), "reported_rounds": 0, "unreported_rounds": 0},
            "interpretation": {"focus": [], "missing": []},
        }
        try:
            if mode == "offline":
                if client is not None:
                    raise InputError("离线模式不接收模型客户端")
                plan = task_for(query, self.engine)
                outcome["intent"] = plan.intent
                if len(plan.calls) > self.limits.max_tools:
                    raise InputError("离线计划超出工具调用次数上限")
                for count, (name, params) in enumerate(plan.calls, 1):
                    tools.call(f"offline-{count}", name, params)
            else:
                if mode == "mock" and client is None:
                    plan = task_for(query, self.engine)
                    outcome["intent"] = plan.intent
                    client = MockClient.for_task(plan)
                if client is None or client.mode != mode:
                    raise InputError("缺少与所选模式一致的模型客户端")
                outcome.update(provider=client.provider, model=client.model)
                counters = {"api_requests": "request_count", "http_responses": "http_responses", "http_successes": "http_successes"}
                start = {key: getattr(client, field, 0) for key, field in counters.items()}
                try:
                    tools.allowed_shifts = scenario_deltas(query)
                    self._model_loop(query, tools, client, outcome)
                finally:
                    for key, field in counters.items():
                        outcome[key] = getattr(client, field, 0) - start[key]
        except (InputError, ModelError) as error:
            outcome.update(error=redact(str(error)), status="partial" if tools.outputs else "failed")
        try:
            check_pricing(tools.outputs, tools.events)
        except (ValueError, KeyError, IndexError, TypeError):
            outcome.update(error="工具定价一致性核对失败，发行定价已撤回", status="failed")
            tools.outputs.pop("issue_pricing", None)
            tools.outputs.pop("subscription_review", None)
            tools.outputs.pop("pricing_sensitivity", None)
            for item in tools.events:
                if item["tool"] in {"issue_pricing", "subscription_review", "pricing_sensitivity"}:
                    item["status"] = "quarantined"
                    item["exception_reason"] = outcome["error"]
        interpretation = outcome["interpretation"]
        interpretation["missing"] = verified_missing(
            interpretation["missing"], query, self.engine.target, tools.allowed_shifts, tools.outputs, tools.events,
        )
        if outcome["status"] == "completed":
            if not tools.outputs and not outcome["interpretation"]["missing"]:
                outcome.update(status="review", error="未获得支持研究结论的工具结果")
            elif outcome["interpretation"]["missing"] or any(item["status"] != "ok" for item in tools.events):
                outcome["status"] = "review"
        outcome["events"] = tools.events
        outcome["outputs"] = tools.outputs
        outcome["sources"] = sources(tools.events)
        outcome["human_review"] = list(dict.fromkeys(
            str(note) for item in tools.events for note in item["human_review"]
        ))
        outcome["report_md"] = report(outcome)
        return outcome

    def _model_loop(self, query, tools, client, outcome):
        user = {
            "task": query, "selected_bond": self.engine.target.bond_id, "issuer": self.engine.target.issuer,
            "industry": self.engine.target.industry, "as_of": self.engine.as_of.isoformat(),
            "data_type": self.engine.data_type,
        }
        messages = [
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": json.dumps(redact(user), ensure_ascii=False)},
        ]
        seen = set()
        for _ in range(self.limits.max_rounds):
            outcome["model_turns"] += 1
            try:
                turn = client.complete(messages, tools.schemas())
            except ModelError as error:
                if error.usage is not None:
                    usage_update(outcome["usage"], error.usage)
                raise
            if not isinstance(turn, ModelTurn) or not isinstance(turn.message, dict) or turn.message.get("role") != "assistant":
                raise ModelError("模型消息必须由 assistant 发起")
            usage_update(outcome["usage"], turn.usage)
            batch = tool_batch(turn.message.get("tool_calls"), seen, self.limits.max_tools - len(tools.events))
            if not batch:
                outcome["interpretation"] = final_interpretation(turn.message.get("content"))
                return
            messages.append(turn.message)
            for call_id, name, params in batch:
                item = tools.call(call_id, name, params)
                response = {"status": item["status"], "result": item["result"]}
                messages.append({
                    "role": "tool", "tool_call_id": call_id,
                    "content": json.dumps(response, ensure_ascii=False, allow_nan=False),
                })
        raise ModelError("达到模型交互轮数上限")
