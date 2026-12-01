"""Opt-in live tool-calling smoke check with the public simulated case."""
import argparse
import json

from bond_agent import Agent, Limits
from bond_agent.model import ModelError, PROVIDERS, model_client
from bond_pricing import PricingEngine
from bond_pricing.demo import original_case


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", choices=tuple(PROVIDERS))
    parser.add_argument("--confirm-live", action="store_true", help="明确授权可能计费的多轮请求")
    args = parser.parse_args()
    if not args.confirm_live:
        parser.error("需要 --confirm-live 才会发起收费接口请求")
    try:
        client = model_client(args.provider)
    except ModelError as error:
        parser.exit(2, str(error) + "\n")
    client.max_tokens = min(client.max_tokens, 220)
    client.max_requests = min(client.max_requests, 5)
    client.max_retries = 0
    result = Agent(PricingEngine(original_case()), limits=Limits(max_rounds=5, max_tools=4)).run(
        "请只核验以下两个工具的多轮调用。第一轮只调用 bond_info，收到结果后再单独调用 benchmark_curve（目标默认期限）。"
        "收到两个结果后按系统 JSON 格式结束。目标是 DEMO-TARGET，所有数据均为公开模拟。",
        mode="llm", client=client,
    )
    successful = [event["tool"] for event in result["events"] if event["status"] == "ok"]
    # Two successful tools and three service turns demonstrate tool results were returned to the model.
    ok = result["status"] == "completed" and result["model_turns"] >= 3 and successful == ["bond_info", "benchmark_curve"]
    print(json.dumps({
        "provider": client.provider, "model": client.model, "ok": ok, "api_requests": result["api_requests"],
        "http_responses": result["http_responses"], "model_turns": result["model_turns"], "usage": result["usage"],
        "tool_statuses": [{key: event[key] for key in ("tool", "status")} for event in result["events"]],
        "error": result["error"] or (None if ok else "未达到预期的两工具多轮执行顺序"),
    }, ensure_ascii=False, indent=2))
    return 0 if ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
