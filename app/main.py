from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from app.agent import SYSTEM_PROMPT, run_agent
from app.data_store import DataStore
from app.db import init_db, list_work_orders
from app.llm import chat, ensure_model, model_status, set_status, warmup
from app.tools import TOOL_DEFINITIONS

store: DataStore | None = None
_chat_lock = asyncio.Lock()


@asynccontextmanager
async def lifespan(_: FastAPI):
    global store
    init_db()
    store = DataStore()
    task = None
    if os.getenv("SKIP_MODEL_LOAD") == "1":
        set_status("ready", "Model load skipped", ready=True)
    else:
        task = asyncio.create_task(_boot_model())
    yield
    if task:
        task.cancel()


async def _boot_model() -> None:
    await ensure_model()
    try:
        ready_messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": "Ready."},
        ]
        await warmup(ready_messages, TOOL_DEFINITIONS)
        await warmup(ready_messages, None)
        set_status("ready", f"{model_status()['model']} is loaded", ready=True)
    except Exception as exc:  # noqa: BLE001
        set_status("ready", f"{model_status()['model']} is loaded; warmup skipped: {exc}", ready=True)


app = FastAPI(title="GIFT City Ops Assistant", lifespan=lifespan)


class ChatRequest(BaseModel):
    session_id: str = Field(..., min_length=1)
    message: str = Field(..., min_length=1)


@app.get("/health")
def health() -> dict:
    status = model_status()
    return {
        "status": "ok" if status["model_loaded"] else "degraded",
        "model_loaded": status["model_loaded"],
        "model": status["model"],
        "detail": status["detail"],
    }


@app.post("/chat")
async def chat_endpoint(payload: ChatRequest) -> dict:
    if store is None:
        raise HTTPException(status_code=503, detail="Data store is not ready")
    status = model_status()
    if not status["model_loaded"]:
        raise HTTPException(
            status_code=503,
            detail=f"Model is not loaded: {status['detail'] or status['status']}",
        )
    try:
        await asyncio.wait_for(_chat_lock.acquire(), timeout=0.01)
    except TimeoutError:
        raise HTTPException(
            status_code=429,
            detail="A chat request is already running on this CPU. Wait for it to finish, then retry once.",
        )
    try:
        result = await run_agent(store, payload.session_id, payload.message, chat)
    finally:
        _chat_lock.release()
    return {
        "session_id": result["session_id"],
        "answer": result["answer"],
        "tool_calls": result["tool_calls"],
    }


@app.get("/work-orders")
def work_orders() -> dict:
    return {"work_orders": list_work_orders()}
