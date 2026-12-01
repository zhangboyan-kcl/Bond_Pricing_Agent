"""Tool schemas, prerequisite checks and adapters over the pricing engine."""
from dataclasses import dataclass
import json

from bond_pricing.backtest import validate_outcomes
from bond_pricing.schema import InputError, integer, load_json, mapping, number, string

from .events import event, redact
from .knowledge import KnowledgeBase

BOND_ID = {"type": "string", "description": "所选案例的目标债券编号"}
ISSUER = {"type": "string", "description": "本地案例中已知的发行主体名称"}
TERM = {"type": "number", "minimum": 1 / 365, "maximum": 50}
DELTA = {"type": "number", "minimum": -1000, "maximum": 1000, "description": "用户指定的信用利差变动 BP"}


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    properties: dict
    required: tuple
    run: object
    dependencies: tuple = ()

    def schema(self):
        return {
            "type": "function",
            "function": {
                "name": self.name, "description": self.description,
                "parameters": {
                    "type": "object", "properties": self.properties,
                    "required": list(self.required), "additionalProperties": False,
                },
            },
        }

    def validate(self, arguments):
        data = mapping(arguments, "tool arguments")
        if data.keys() - self.properties.keys() or set(self.required) - data.keys():
            raise InputError("工具参数缺失或包含未定义字段")
        result = {}
        for key, value in data.items():
            spec = self.properties[key]
            minimum, maximum = spec.get("minimum"), spec.get("maximum")
            if spec["type"] == "string":
                result[key] = string(value, key)
            elif spec["type"] == "integer":
                result[key] = integer(value, key, minimum, maximum)
            else:
                result[key] = number(value, key, minimum, maximum)
        return result


def compact_public_evidence(value):
    if isinstance(value, list):
        return [compact_public_evidence(item) for item in value]
    if not isinstance(value, dict):
        return value
    if {"source", "published_on", "data_type", "position"} <= value.keys():
        # The full source URL stays attached to the local execution record.
        return {key: value[key] for key in ("title", "published_on", "period_end", "position") if value.get(key)}
    return {key: compact_public_evidence(item) for key, item in value.items()}


class Tools:
    def __init__(self, engine, library=None, *, allowed_shifts=None, research=None):
        subject = research or engine
        if research is not None and library is not None:
            raise InputError("内置事前研究只使用已核实的案例证据")
        self.engine = subject
        self.research = research
        self.allowed_shifts = allowed_shifts
        self.library = library if library is not None else KnowledgeBase.for_case(subject)
        self.completed = set()
        self.outputs = {}
        self.events = []
        bond = {"bond_id": BOND_ID}
        issuer = {"issuer": ISSUER}
        specs = [
            Tool("bond_info", "查询目标债券市场、评级、条款及证据", bond, ("bond_id",), lambda _: subject.bond_info()),
            Tool("industry_issuance", "统计本地行业发行、期限、规模、评级和利差", {"industry": {"type": "string"}},
                 ("industry",), lambda p: subject.industry(p["industry"])),
            Tool("comparable_bonds", "显示逐券筛选、相似度、权重和发行利差", bond, ("bond_id",),
                 lambda _: subject.selection, ("bond_info",)),
            Tool("issuer_credit", "查询主体财务指标、同行比较及缺失项", issuer, ("issuer",), lambda p: subject.profile(p["issuer"])),
            Tool("debt_stress", "计算主体偿债覆盖和三档压力，需先查询该主体信用", issuer, ("issuer",),
                 lambda p: subject.profile(p["issuer"])["stress_test"], ("issuer_credit",)),
            Tool("search_knowledge", "以词项查询本地业务材料，按段落、行或页返回引用",
                 {"query": {"type": "string"}, "limit": {"type": "integer", "minimum": 1, "maximum": 10}},
                 ("query",), lambda p: self.library.search(p["query"], p.get("limit", 4))),
        ]
        if engine is not None:
            specs.extend((
                Tool("benchmark_curve", "查找精确节点或线性插值。定价前请省略 term_years，使用目标期限",
                     {**bond, "term_years": TERM}, ("bond_id",), lambda p: engine.benchmark(p.get("term_years")), ("bond_info",)),
                Tool("terms_analysis", "对比增信和条款，显示调整证据及审批", bond, ("bond_id",),
                     lambda _: engine.terms, ("comparable_bonds",)),
                Tool("market_change", "同口径市场信用利差动态调整与缺失来源", bond, ("bond_id",),
                     lambda _: engine.market, ("comparable_bonds",)),
                Tool("issue_pricing", "检查正式定价闸门并计算可用的正式估值。依赖默认期限基准、可比、条款和市场工具",
                     bond, ("bond_id",), lambda _: engine.pricing,
                     ("benchmark_curve", "comparable_bonds", "terms_analysis", "market_change")),
            ))
        gate = "issue_pricing" if engine is not None else "valuation_status"
        specs.append(Tool("subscription_review", "簿记与人工复核。需先检查定价状态，并获取目标主体信用与偿债",
                          bond, ("bond_id",), lambda _: subject.subscription, (gate, "issuer_credit", "debt_stress")))
        if research is not None:
            specs.extend((
                Tool("research_evidence", "读取引用发行前原始披露的信用风险、资金口径和待补证据",
                     bond, ("bond_id",), lambda _: research.research_evidence, ("bond_info",)),
                Tool("valuation_status", "区分正式估值、条件性估值与暂停定价，返回正式闸门与复核项",
                     bond, ("bond_id",), lambda _: research.valuation(), ("bond_info",)),
            ))
        if research is not None and engine is not None:
            specs.append(Tool(
                "conditional_pricing",
                "复算同主体历史券与隐含 AAA 市场代理的条件估值。须先执行正式定价工具检查闸门。"
                "无需输入假设，返回代理依据、区间、信用敏感性及市场变化取零对照。",
                bond, ("bond_id",), lambda _: research.conditional(), ("issue_pricing",),
            ))
        if engine is not None:
            specs.append(Tool("pricing_sensitivity", "按用户指定 BP 计算信用利差情景",
                              {**bond, "delta_bp": DELTA}, ("bond_id", "delta_bp"),
                              lambda p: subject.sensitivity(p["delta_bp"]),
                              ("conditional_pricing" if research is not None else "issue_pricing",)))
        if subject.data_type == "simulated":
            specs.append(Tool("historical_validation", "检验模拟案例独立提供的模拟发行结果",
                              {}, (), self.historical_validation))
        self.specs = {spec.name: spec for spec in specs}

    def schemas(self):
        return [spec.schema() for spec in self.specs.values()]

    def model_result(self, event):
        result = event["result"]
        if self.research is None or "error" in result:
            return result
        name = event["tool"]
        if name == "issuer_credit":
            result = {key: value for key, value in result.items() if key not in {"peers", "financials", "stress_test"}}
        elif name == "comparable_bonds":
            # Separate tools supply curve nodes and full terms. The model retains
            # weights, exclusions, issuance spreads and their evidence here.
            result = {**result, "entries": [
                {key: value for key, value in row.items() if key not in {"benchmark", "bond", "components", "raw_weight"}}
                for row in result["entries"]
            ]}
        elif name in {"benchmark_curve", "conditional_pricing"}:
            result = {key: value for key, value in result.items() if key not in {"curve", "baseline"}}
        return compact_public_evidence(result)

    def historical_validation(self, _arguments):
        settings = mapping(self.engine.case.get("validation", {}), "validation")
        return validate_outcomes(
            settings.get("outcomes", []), settings.get("evaluation_date", self.engine.as_of.isoformat()), self.engine.data_type,
        )

    @staticmethod
    def key(name, arguments):
        return name, json.dumps(arguments, sort_keys=True, ensure_ascii=False)

    def dependency_args(self, name, arguments):
        fields = self.specs[name].properties
        if "issuer" in fields:
            return {"issuer": arguments.get("issuer", self.engine.target.issuer)}
        if "bond_id" in fields:
            return {"bond_id": self.engine.target.bond_id}
        return {}

    def call(self, call_id, name, raw_arguments):
        arguments = raw_arguments
        try:
            if isinstance(raw_arguments, str):
                if len(raw_arguments) > 8000:
                    raise InputError("工具参数消息超出长度限制")
                arguments = load_json(raw_arguments)
            spec = self.specs.get(name)
            if spec is None:
                raise InputError("工具名称未注册")
            arguments = spec.validate(arguments)
            if "bond_id" in arguments and arguments["bond_id"] != self.engine.target.bond_id:
                raise InputError("债券编号与已选择的目标券不一致")
            if name == "pricing_sensitivity" and self.allowed_shifts is not None and arguments["delta_bp"] not in self.allowed_shifts:
                raise InputError("情景 BP 必须来自用户明确指定的幅度")
            needs = [name for name in spec.dependencies if self.key(name, self.dependency_args(name, arguments)) not in self.completed]
            if needs:
                result = {"error": {"type": "dependency", "message": f"须先执行：{', '.join(needs)}"}, "review_items": needs}
                status = "blocked"
            else:
                result = spec.run(arguments)
                self.completed.add(self.key(name, arguments))
                status = "blocked" if (result.get("status") in {"blocked", "pending_review"} or result.get("eligible") is False) else "ok"
                self.outputs[name] = redact(result)
        except InputError as error:
            result, status = {"error": {"type": "invalid_input", "message": str(error)}}, "error"
        except Exception:
            result, status = {"error": {"type": "internal", "message": "工具执行失败，需检查本地输入和实现"}}, "error"
        record = event(call_id, name, arguments, status, result)
        self.events.append(record)
        return record
