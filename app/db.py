from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Lock

from app import config

IST = timezone(timedelta(hours=5, minutes=30))
_LOCK = Lock()


def _connect(db_path: Path | None = None) -> sqlite3.Connection:
    path = Path(db_path or config.DB_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def init_db(db_path: Path | None = None) -> None:
    with _LOCK:
        conn = _connect(db_path)
        try:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS work_orders (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    building_id TEXT NOT NULL,
                    building_name TEXT NOT NULL,
                    sop_id TEXT,
                    priority TEXT NOT NULL,
                    assigned_team TEXT NOT NULL,
                    title TEXT NOT NULL,
                    description TEXT NOT NULL,
                    status TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sessions (
                    session_id TEXT PRIMARY KEY,
                    messages_json TEXT NOT NULL,
                    memory_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )
            conn.commit()
        finally:
            conn.close()


def now_ist() -> str:
    return datetime.now(IST).isoformat()


def insert_work_order(payload: dict, db_path: Path | None = None) -> dict:
    with _LOCK:
        conn = _connect(db_path)
        try:
            cur = conn.execute(
                """
                INSERT INTO work_orders (
                    created_at, building_id, building_name, sop_id, priority,
                    assigned_team, title, description, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    now_ist(),
                    payload["building_id"],
                    payload["building_name"],
                    payload.get("sop_id"),
                    payload["priority"],
                    payload["assigned_team"],
                    payload["title"],
                    payload["description"],
                    "open",
                ),
            )
            conn.commit()
            row = conn.execute(
                "SELECT * FROM work_orders WHERE id = ?", (cur.lastrowid,)
            ).fetchone()
            return dict(row)
        finally:
            conn.close()


def list_work_orders(db_path: Path | None = None) -> list[dict]:
    with _LOCK:
        conn = _connect(db_path)
        try:
            rows = conn.execute(
                "SELECT * FROM work_orders ORDER BY id ASC"
            ).fetchall()
            return [dict(row) for row in rows]
        finally:
            conn.close()


def load_session(session_id: str, db_path: Path | None = None) -> dict:
    with _LOCK:
        conn = _connect(db_path)
        try:
            row = conn.execute(
                "SELECT * FROM sessions WHERE session_id = ?", (session_id,)
            ).fetchone()
            if not row:
                return {"messages": [], "memory": {}}
            return {
                "messages": json.loads(row["messages_json"]),
                "memory": json.loads(row["memory_json"]),
            }
        finally:
            conn.close()


def save_session(
    session_id: str,
    messages: list[dict],
    memory: dict,
    db_path: Path | None = None,
) -> None:
    with _LOCK:
        conn = _connect(db_path)
        try:
            conn.execute(
                """
                INSERT INTO sessions (session_id, messages_json, memory_json, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(session_id) DO UPDATE SET
                    messages_json = excluded.messages_json,
                    memory_json = excluded.memory_json,
                    updated_at = excluded.updated_at
                """,
                (session_id, json.dumps(messages), json.dumps(memory), now_ist()),
            )
            conn.commit()
        finally:
            conn.close()
