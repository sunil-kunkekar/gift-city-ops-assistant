from __future__ import annotations

from typing import Any

import httpx

from app.config import LLM_BASE_URL, LLM_MAX_TOKENS, LLM_TIMEOUT_S, MODEL_NAME

_ready = False
_status = "not_started"
_detail = ""


def model_status() -> dict:
    return {
        "model": MODEL_NAME,
        "model_loaded": _ready,
        "status": _status,
        "detail": _detail,
        "llm_base_url": LLM_BASE_URL,
    }


def set_status(status: str, detail: str = "", ready: bool = False) -> None:
    global _ready, _status, _detail
    _status = status
    _detail = detail
    _ready = ready


async def _sleep(seconds: float) -> None:
    import asyncio

    await asyncio.sleep(seconds)


async def ensure_model() -> None:
    set_status("connecting", "Waiting for the local llama.cpp server")
    timeout = httpx.Timeout(10.0, connect=5.0)
    async with httpx.AsyncClient(timeout=timeout) as client:
        last_error = "llama.cpp is not reachable"
        while True:
            try:
                response = await client.get(f"{LLM_BASE_URL}/health")
                if response.status_code == 200:
                    set_status("loaded", f"{MODEL_NAME} is loaded", ready=False)
                    return
                last_error = f"health returned {response.status_code}"
            except Exception as exc:  # noqa: BLE001
                last_error = str(exc)
            set_status("loading", last_error, ready=False)
            await _sleep(2)


async def warmup(messages: list[dict], tools: list[dict] | None = None) -> None:
    set_status("warming", "Warming the prompt cache", ready=False)
    await chat(messages, tools, max_tokens=1)


async def chat(
    messages: list[dict],
    tools: list[dict] | None = None,
    max_tokens: int | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "model": MODEL_NAME,
        "messages": messages,
        "temperature": 0.1,
        "max_tokens": LLM_MAX_TOKENS if max_tokens is None else max_tokens,
        "stream": False,
    }
    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = "auto"
    timeout = httpx.Timeout(LLM_TIMEOUT_S, connect=10.0)
    async with httpx.AsyncClient(timeout=timeout) as client:
        response = await client.post(f"{LLM_BASE_URL}/v1/chat/completions", json=payload)
        response.raise_for_status()
        body = response.json()
    choice = (body.get("choices") or [{}])[0]
    message = choice.get("message") or {}
    return {"message": message, "raw": body}
