"""Genon executor 클라이언트 (§3.3). 예약 한 건 = client.post 한 번. 재시도는 run_ordered 몫."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

import httpx

from release_watcher.collectors.base import make_client

from .budget import Budget, worst_cost

MODELS = {
    "haiku": "anthropic/claude-haiku-5.5",
    "sonnet": "anthropic/claude-sonnet-5.5",
    "sol": "openai/gpt-6.1-sol",
    "terra": "openai/gpt-6.1-terra",
}
ENDPOINT = "https://api.genon.ai/v1/chat/completions"
ENV_FILE = Path(__file__).resolve().parent.parent / ".env"


@dataclass
class Result:
    output: dict | None
    cost: float | None
    raw: dict | None
    error: str | None


def _api_key() -> str:
    key = os.environ.get("GENON_API_KEY")
    if not key and ENV_FILE.exists():
        for line in ENV_FILE.read_text().splitlines():
            k, sep, v = line.partition("=")
            if sep and k.strip() == "GENON_API_KEY":
                key = v.strip().strip("'\"")
    if not key:
        raise RuntimeError("GENON_API_KEY is not set (environment or .env)")
    return key


def call(model_key: str, prompt: str, schema: dict, budget: Budget, phase: str,
         max_tokens: int = 2000, client: httpx.Client | None = None) -> Result:
    model = MODELS[model_key]
    key = _api_key()
    body = json.dumps({
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": max_tokens,
        "response_format": {"type": "json_schema",
                            "json_schema": {"name": "out", "strict": True, "schema": schema}},
    }).encode()
    # 토큰 수 <= 바이트 수, 그래서 body 바이트 수가 입력 토큰의 보수적 상한이다.
    rid = budget.reserve(worst_cost(model, len(body), max_tokens), phase)  # BudgetExceeded 는 전파
    own = client is None
    client = client or make_client()
    try:
        resp = client.post(ENDPOINT, content=body, headers={
            "Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    except httpx.HTTPError as e:
        budget.settle(rid, None)
        return Result(None, None, None, f"transport_error: {type(e).__name__}")
    finally:
        if own:
            client.close()
    try:
        raw = resp.json()
    except ValueError:
        raw = None
    usage = raw.get("usage") if isinstance(raw, dict) else None
    cost = usage.get("cost") if isinstance(usage, dict) else None
    cost = float(cost) if isinstance(cost, (int, float)) else None
    budget.settle(rid, cost)
    if resp.status_code >= 400:
        return Result(None, cost, None, f"http_{resp.status_code}")  # 본문에 키가 에코될 수 있어 raw 를 버린다
    try:
        output = json.loads(raw["choices"][0]["message"]["content"])
        if not isinstance(output, dict):
            raise ValueError
    except (ValueError, KeyError, IndexError, TypeError):
        return Result(None, cost, raw, "invalid_json")
    return Result(output, cost, raw, None)
