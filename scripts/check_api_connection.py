"""Opt-in live smoke check. One bounded probe after an explicit confirmation flag."""
import argparse
import json

from bond_agent.model import ModelError, PROVIDERS, model_client


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", choices=tuple(PROVIDERS))
    parser.add_argument("--confirm-live", action="store_true", help="明确授权一次可能计费的实际请求")
    args = parser.parse_args()
    if not args.confirm_live:
        parser.error("需要 --confirm-live 才会发起收费接口请求")
    try:
        client = model_client(args.provider)
    except ModelError as error:
        parser.exit(2, str(error) + "\n")
    client.max_tokens = min(client.max_tokens, 32)
    client.max_requests = 1
    client.max_retries = 0
    error = None
    try:
        turn = client.complete(
            [{"role": "user", "content": "仅返回 OK。This is a connectivity probe."}], [],
        )
        usage = turn.usage
        if not isinstance(turn.message.get("content"), str) or not turn.message["content"].strip():
            raise ModelError("连接响应缺少正文", usage=usage)
    except ModelError as failure:
        error, usage = str(failure), failure.usage
    print(json.dumps({
        "provider": client.provider, "model": client.model, "ok": error is None, "error": error,
        "api_requests": client.request_count, "http_responses": client.http_responses, "usage": usage,
    }, ensure_ascii=False, indent=2))
    return 2 if error else 0


if __name__ == "__main__":
    raise SystemExit(main())
