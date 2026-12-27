import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

DATA_DIR = Path(os.getenv("DATA_DIR", str(ROOT / "data")))
DB_PATH = Path(os.getenv("DB_PATH", str(ROOT / "data" / "gift_ops.db")))
LLM_BASE_URL = os.getenv("LLM_BASE_URL", "http://127.0.0.1:8080").rstrip("/")
MODEL_NAME = os.getenv("MODEL_NAME", "qwen2.5-3b-instruct")
MAX_AGENT_STEPS = int(os.getenv("MAX_AGENT_STEPS", "5"))
LLM_TIMEOUT_S = float(os.getenv("LLM_TIMEOUT_S", "600"))
LLM_MAX_TOKENS = int(os.getenv("LLM_MAX_TOKENS", "96"))
NUM_CTX = int(os.getenv("NUM_CTX", "2048"))
MAX_HISTORY_TURNS = int(os.getenv("MAX_HISTORY_TURNS", "2"))
