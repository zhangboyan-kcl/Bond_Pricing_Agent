"""Run the model on a local JSON case or the recovered scenario."""
import argparse
import json
from pathlib import Path

from . import PricingEngine
from .demo import original_case
from .schema import load_json


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", type=Path, help="包含可追溯本地数据的定价案例 JSON")
    parser.add_argument("--output", type=Path, help="保存可审阅的计算明细")
    args = parser.parse_args()
    try:
        case = load_json(args.case.read_text(encoding="utf-8-sig")) if args.case else original_case()
        report = PricingEngine(case).run()
        result = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False)
        if args.output:
            args.output.write_text(result + "\n", encoding="utf-8")
        else:
            print(result)
    except (OSError, ValueError) as error:
        parser.exit(2, f"定价失败：{error}\n")


if __name__ == "__main__":
    main()
