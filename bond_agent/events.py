"""In-memory execution record. Saved logs are local artifacts."""
from datetime import datetime, timezone
import json
import re

SECRET = re.compile(
    r"(?i)(?:sk-(?:proj-|svcacct-)?[\w-]{12,}|gh[pousr]_[a-z0-9]{12,}|github_pat_[a-z0-9_]{12,}|bearer[ \t]+[\w.-]{8,})"
)
PRIVATE_FIELDS = {"api_key", "authorization", "access_token", "password", "openai_api_key", "deepseek_api_key"}


def redact(value):
    if isinstance(value, dict):
        return {key: "[REDACTED]" if key.lower() in PRIVATE_FIELDS else redact(item) for key, item in value.items()}
    if isinstance(value, list) or isinstance(value, tuple):
        return [redact(item) for item in value]
    if isinstance(value, str):
        return SECRET.sub("[REDACTED]", value)
    return value


def sources(value):
    found = {}

    def visit(node):
        if isinstance(node, dict):
            if {"source", "published_on", "data_type", "position"} <= node.keys():
                found[json.dumps(node, ensure_ascii=False, sort_keys=True)] = node
            for item in node.values():
                visit(item)
        elif isinstance(node, list):
            for item in node:
                visit(item)

    visit(value)
    return list(found.values())


def event(call_id, name, arguments, status, result):
    clean = redact(result)
    error = clean.get("error")
    return {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
        "call_id": redact(call_id), "tool": redact(name), "arguments": redact(arguments),
        "status": status, "result": clean, "sources": sources(clean),
        "exception_reason": error.get("message") if error else None,
        "human_review": clean.get("review_items", clean.get("review", [])),
    }
