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


class Tools:
    def __init__(self, engine, library=None, *, allowed_shifts=None):
        self.engine = engine
        self.allowed_shifts = allowed_shifts
        self.library = library if library is not None else KnowledgeBase.for_case(engine)
        self.completed = set()
        self.outputs = {}
        self.events = []
        bond = {"bond_id": BOND_ID}
        issuer = {"issuer": ISSUER}
        self.specs = {spec.name: spec for spec in (
            Tool("bond_info", "查询目标债券市场、评级、条款及证据", bond, ("bond_id",), lambda _: engine.bond_info()),
            Tool("industry_issuance", "统计本地行业发行、期限、规模、评级和利差", {"industry": {"type": "string"}},
                 ("industry",), lambda p: engine.industry(p["industry"])),
            Tool("comparable_bonds", "显示逐券筛选、相似度、权重和发行利差", bond, ("bond_id",),
                 lambda _: engine.selection, ("bond_info",)),
            Tool("benchmark_curve", "查找精确节点或线性插值。定价前请省略 term_years，使用目标期限",
                 {**bond, "term_years": TERM}, ("bond_id",), lambda p: engine.benchmark(p.get("term_years")), ("bond_info",)),
            Tool("issuer_credit", "查询主体财务指标、同行比较及缺失项", issuer, ("issuer",), lambda p: engine.profile(p["issuer"])),
            Tool("debt_stress", "计算主体偿债覆盖和三档压力，需先查询该主体信用", issuer, ("issuer",),
                 lambda p: engine.profile(p["issuer"])["stress_test"], ("issuer_credit",)),
            Tool("terms_analysis", "对比增信和条款，显示调整证据及审批", bond, ("bond_id",),
                 lambda _: engine.terms, ("comparable_bonds",)),
            Tool("market_change", "同口径市场信用利差动态调整与缺失来源", bond, ("bond_id",),
                 lambda _: engine.market, ("comparable_bonds",)),
            Tool("issue_pricing", "定价及参考区间。依赖 benchmark_curve（默认目标期限）、comparable_bonds、terms_analysis、market_change",
                 bond, ("bond_id",), lambda _: engine.pricing,
                 ("benchmark_curve", "comparable_bonds", "terms_analysis", "market_change")),
            Tool("subscription_review", "簿记、最低收益率参考及人工复核。依赖定价与目标主体信用、偿债压力结果",
                 bond, ("bond_id",), lambda _: engine.subscription, ("issue_pricing", "issuer_credit", "debt_stress")),
            Tool("pricing_sensitivity", "对明确指定的信用利差 BP 做情景变化，依赖 issue_pricing",
                 {**bond, "delta_bp": DELTA}, ("bond_id", "delta_bp"), lambda p: engine.sensitivity(p["delta_bp"]), ("issue_pricing",)),
            Tool("historical_validation", "检验用户在案例中独立提交的发行结果，报告误差 BP、MAE 和 RMSE",
                 {}, (), self.historical_validation),
            Tool("search_knowledge", "以词项查询本地业务材料，按段落、行或页返回引用",
                 {"query": {"type": "string"}, "limit": {"type": "integer", "minimum": 1, "maximum": 10}},
                 ("query",), lambda p: self.library.search(p["query"], p.get("limit", 4))),
        )}

    def schemas(self):
        return [spec.schema() for spec in self.specs.values()]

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
