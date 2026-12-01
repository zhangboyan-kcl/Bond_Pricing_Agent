"""Run offline, mock or explicitly configured real Agent mode."""
import argparse
import json
from pathlib import Path

from bond_pricing import InputError, PricingEngine
from bond_pricing.demo import original_case
from .knowledge import import_case
from .model import ModelError, PROVIDERS, model_client
from .runtime import Agent, Limits


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--task", default="完整科创债打新分析")
    parser.add_argument("--mode", choices=("offline", "mock", "llm"), default="offline")
    parser.add_argument("--provider", choices=tuple(PROVIDERS), help="真实模式供应商，默认使用 BOND_MODEL_PROVIDER")
    parser.add_argument("--case", type=Path)
    parser.add_argument("--log", type=Path, help="本地 JSON 运行明细文件，建议保存到 logs/")
    args = parser.parse_args()
    try:
        engine = PricingEngine(import_case(args.case.read_bytes()) if args.case else original_case())
        client = model_client(args.provider) if args.mode == "llm" else None
        limits = Limits.from_env() if args.mode == "llm" else None
        result = Agent(engine, limits=limits).run(args.task, mode=args.mode, client=client)
        if args.log:
            args.log.parent.mkdir(parents=True, exist_ok=True)
            args.log.write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
        print(result["report_md"], end="")
        if result["error"]:
            raise SystemExit(2)
    except (InputError, ModelError, OSError) as error:
        parser.exit(2, f"Agent 运行失败：{error}\n")


if __name__ == "__main__":
    main()
