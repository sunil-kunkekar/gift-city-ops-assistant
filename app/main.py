from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from app.agent import run_agent
from app.data_store import DataStore
from app.db import init_db, list_work_orders
from app.llm import chat, ensure_model, model_status, set_status

store: DataStore | None = None


@asynccontextmanager
async def lifespan(_: FastAPI):
    global store
    init_db()
    store = DataStore()
    task = None
    if os.getenv("SKIP_MODEL_LOAD") == "1":
        set_status("ready", "Model load skipped", ready=True)
    else:
        task = asyncio.create_task(ensure_model())
    yield
    if task:
        task.cancel()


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
    result = await run_agent(store, payload.session_id, payload.message, chat)
    return {
        "session_id": result["session_id"],
        "answer": result["answer"],
        "tool_calls": result["tool_calls"],
    }


@app.get("/work-orders")
def work_orders() -> dict:
    return {"work_orders": list_work_orders()}
