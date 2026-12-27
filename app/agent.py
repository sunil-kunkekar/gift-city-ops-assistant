from __future__ import annotations

import json
import re
from typing import Any, Awaitable, Callable

from app.config import MAX_AGENT_STEPS, MAX_HISTORY_TURNS
from app.data_store import DataStore
from app.db import load_session, save_session
from app.tools import TOOL_DEFINITIONS, compact_result, dispatch

ChatFn = Callable[[list[dict], list[dict] | None], Awaitable[dict]]

SYSTEM_PROMPT = """You are the GIFT City operations assistant.
Use tools for every fact. Never invent buildings, dates, readings, teams, or SOP rules.
Sensor data covers 7-13 December 2026 IST only. If a date or building is missing, say so.
Every number in the answer must come from a tool result.
Buildings: Tower 1=GIFT-T1, Tower 2=GIFT-T2, Riverfront Residences=GIFT-R1, data centre=GIFT-D1.
For "was anything wrong", call check_sop. Call create_work_order only if the operator asks to raise one.
There is no delete tool. If a named building does not exist, say it is unknown.
Keep answers short. If you need a tool, call it. Otherwise reply with JSON only: {"name":"tool_name","arguments":{...}}
"""

IDENTITY_HINT = re.compile(
    r"\b(kind|type|manager|manages|facility manager|who|floors|name)\b",
    re.IGNORECASE,
)
FACT_HINT = re.compile(
    r"\b(water|energy|kwh|pm2\.?5|chill|chw|sop|work order|ticket|overnight|"
    r"leak|reading|temperature|december|week|worst|delete|raise|create)\b",
    re.IGNORECASE,
)

CREATE_INTENT = re.compile(
    r"\b(raise|create|open|file|submit|issue|make)\b.*\b(work order|ticket)\b|"
    r"\b(work order|ticket)\b.*\b(raise|create|open|file|submit|issue)\b|"
    r"\bgo ahead\b|\bdo it\b|\byes,? raise\b",
    re.IGNORECASE,
)
AFFIRM = re.compile(r"^\s*(ok|okay|yes|yep|sure|please do|go ahead)[\s,.!]*$", re.IGNORECASE)


def mentioned_known_buildings(store: DataStore, message: str) -> list[dict]:
    found: list[dict] = []
    seen: set[str] = set()
    text = message or ""
    for match in re.findall(r"\bGIFT-[A-Z0-9]+\b", text, flags=re.IGNORECASE):
        building = store.resolve_building(match)
        if building and building["building_id"] not in seen:
            found.append(building)
            seen.add(building["building_id"])
    lowered = text.lower()
    aliases = [
        ("tower 1", "GIFT-T1"),
        ("tower 2", "GIFT-T2"),
        ("riverfront", "GIFT-R1"),
        ("data centre", "GIFT-D1"),
        ("data center", "GIFT-D1"),
    ]
    for alias, building_id in aliases:
        if alias in lowered and building_id not in seen:
            found.append(store.buildings_by_id[building_id])
            seen.add(building_id)
    return found


def is_identity_question(message: str) -> bool:
    text = message or ""
    return bool(IDENTITY_HINT.search(text)) and not FACT_HINT.search(text)


def unknown_building_ids(store: DataStore, message: str) -> list[str]:
    found = []
    for match in re.findall(r"\bGIFT-[A-Z0-9]+\b", message or "", flags=re.IGNORECASE):
        building_id = match.upper()
        if building_id not in store.buildings_by_id and building_id not in found:
            found.append(building_id)
    return found


def mentions_unknown_building(answer: str, unknown_ids: list[str]) -> bool:
    text = (answer or "").lower()
    if not any(building_id.lower() in text for building_id in unknown_ids):
        return False
    return any(
        phrase in text
        for phrase in ["unknown", "does not exist", "no building", "not found", "not in the data", "no such"]
    )


def user_allows_work_order(message: str, memory: dict) -> bool:
    text = message or ""
    if CREATE_INTENT.search(text):
        return True
    if AFFIRM.search(text) and memory.get("pending_work_order"):
        return True
    if re.search(r"\bwork order\b", text, re.IGNORECASE) and re.search(
        r"\b(raise|create|open|file|go ahead|please)\b", text, re.IGNORECASE
    ):
        return True
    return False


def parse_arguments(raw: Any) -> dict:
    if raw is None:
        return {}
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return {}
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Malformed tool arguments: {exc}") from exc
        if not isinstance(parsed, dict):
            raise ValueError("Tool arguments must be a JSON object")
        return parsed
    raise ValueError("Tool arguments must be a JSON object")


def extract_tool_calls(message: dict) -> list[dict]:
    calls = []
    for item in message.get("tool_calls") or []:
        function = item.get("function") or item
        calls.append(
            {
                "id": item.get("id"),
                "name": function.get("name") or item.get("name"),
                "arguments": function.get("arguments", item.get("arguments", {})),
            }
        )
    if calls:
        return calls

    content = (message.get("content") or "").strip()
    if not content:
        return []
    fenced = re.search(r"```(?:json)?\s*(\{.*?\}|\[.*?\])\s*```", content, re.DOTALL)
    candidate = fenced.group(1) if fenced else content
    try:
        parsed = json.loads(candidate)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\"name\".*\}", content, re.DOTALL)
        if not match:
            return []
        try:
            parsed = json.loads(match.group(0))
        except json.JSONDecodeError:
            return []
    if isinstance(parsed, dict) and parsed.get("name"):
        return [{"name": parsed.get("name"), "arguments": parsed.get("arguments", {})}]
    if isinstance(parsed, dict) and parsed.get("tool"):
        return [{"name": parsed.get("tool"), "arguments": parsed.get("arguments", {})}]
    if isinstance(parsed, list):
        extracted = []
        for item in parsed:
            if isinstance(item, dict) and (item.get("name") or item.get("tool")):
                extracted.append(
                    {
                        "name": item.get("name") or item.get("tool"),
                        "arguments": item.get("arguments", {}),
                    }
                )
        return extracted
    return []


def numbers_in(text: str) -> set[str]:
    found = set()
    for match in re.findall(r"\d+(?:\.\d+)?", text or ""):
        found.add(match)
        if "." in match:
            found.add(match.rstrip("0").rstrip("."))
        else:
            found.add(f"{int(match)}")
    return found


def ungrounded_numbers(answer: str, evidence: str) -> list[str]:
    allowed = numbers_in(evidence)
    extras = []
    for number in sorted(numbers_in(answer), key=lambda item: (-len(item), item)):
        if number in allowed:
            continue
        if "." in number:
            rounded = str(round(float(number), 2))
            if rounded in allowed or number.rstrip("0").rstrip(".") in allowed:
                continue
        extras.append(number)
    # Ignore small ordinal/count words that often appear as 1-4 buildings or steps.
    return [n for n in extras if n not in {"0", "1", "2", "3", "4"}]


def trim_history(messages: list[dict]) -> list[dict]:
    conversational = [
        m for m in messages if m.get("role") in {"user", "assistant"} and m.get("content")
    ]
    keep = MAX_HISTORY_TURNS * 2
    return conversational[-keep:]


def update_memory(memory: dict, tool_name: str, arguments: dict, result: dict) -> dict:
    memory = dict(memory)
    if result.get("building"):
        building = result["building"]
        memory["last_building_id"] = building.get("building_id")
        memory["last_building_name"] = building.get("name")
    if result.get("building_id") and result.get("building_id") != "all":
        memory["last_building_id"] = result["building_id"]
    if tool_name == "check_sop" and result.get("ok"):
        memory["last_findings"] = result.get("findings", [])[:6]
        actionable = [f for f in result.get("findings", []) if f.get("work_order_needed")]
        memory["pending_work_order"] = actionable[0] if actionable else None
    if tool_name == "search_sops" and result.get("matches"):
        memory["last_sop_ids"] = [m.get("sop_id") for m in result["matches"]]
        memory["last_sop_text"] = result["matches"][0].get("text", "")[:1200]
    if tool_name == "create_work_order" and result.get("work_order"):
        memory["last_work_order"] = result["work_order"]
        memory["pending_work_order"] = None
    if arguments.get("building_id"):
        memory["last_building_id"] = arguments.get("building_id")
    return memory


def memory_block(memory: dict) -> str:
    if not memory:
        return ""
    slim = {
        "last_building_id": memory.get("last_building_id"),
        "last_building_name": memory.get("last_building_name"),
        "last_sop_ids": memory.get("last_sop_ids"),
        "pending_work_order": memory.get("pending_work_order"),
        "last_work_order": memory.get("last_work_order"),
        "last_findings": memory.get("last_findings"),
    }
    return "Session memory from earlier turns:\n" + json.dumps(slim, ensure_ascii=False)


async def run_agent(
    store: DataStore,
    session_id: str,
    message: str,
    chat_fn: ChatFn,
) -> dict:
    session = load_session(session_id)
    history = session["messages"]
    memory = session["memory"]
    allow_create = user_allows_work_order(message, memory)

    messages: list[dict] = [{"role": "system", "content": SYSTEM_PROMPT}]
    memory_text = memory_block(memory)
    if memory_text:
        messages.append({"role": "system", "content": memory_text})
    messages.extend(trim_history(history))
    messages.append({"role": "user", "content": message})

    tool_trace: list[dict] = []
    evidence_parts = [message, json.dumps(memory, ensure_ascii=False)]
    unknown_ids = unknown_building_ids(store, message)
    known_buildings = mentioned_known_buildings(store, message)
    identity_only = bool(known_buildings) and is_identity_question(message) and not unknown_ids
    if known_buildings and not unknown_ids:
        for building in known_buildings:
            result = dispatch(store, "lookup_building", {"query": building["building_id"]})
            compact = compact_result(result)
            evidence_parts.append(compact)
            tool_trace.append(
                {
                    "name": "lookup_building",
                    "arguments": {"query": building["building_id"]},
                    "result": result,
                }
            )
            memory = update_memory(memory, "lookup_building", {"query": building["building_id"]}, result)
            messages.append(
                {
                    "role": "system",
                    "content": "lookup_building already returned: " + compact,
                }
            )
        if identity_only:
            messages.append(
                {
                    "role": "system",
                    "content": "Answer the operator from the lookup_building result. Do not call tools.",
                }
            )
    if unknown_ids:
        note = {
            "ok": False,
            "error": "Unknown building id in the operator question.",
            "unknown_buildings": unknown_ids,
            "known_buildings": [b["building_id"] for b in store.buildings],
        }
        compact = compact_result(note)
        evidence_parts.append(compact)
        tool_trace.append(
            {
                "name": "lookup_building",
                "arguments": {"query": unknown_ids[0]},
                "result": note,
            }
        )
        messages.append(
            {
                "role": "system",
                "content": (
                    "A building named in the question does not exist: "
                    + ", ".join(unknown_ids)
                    + ". Tell the operator that. Do not use readings from another building."
                ),
            }
        )
    seen_calls: dict[str, int] = {}
    last_answer = ""

    for step in range(MAX_AGENT_STEPS):
        try:
            tools = None if identity_only and step == 0 else TOOL_DEFINITIONS
            raw = await chat_fn(messages, tools)
        except Exception as exc:  # noqa: BLE001
            answer = f"The local model could not be reached: {exc}"
            return _finish(session_id, history, memory, message, answer, tool_trace)

        llm_message = raw.get("message") or {}
        calls = extract_tool_calls(llm_message)
        content = (llm_message.get("content") or "").strip()

        if not calls:
            last_answer = content or "I could not produce an answer from the available data."
            extras = ungrounded_numbers(last_answer, " ".join(evidence_parts))
            if unknown_ids and not mentions_unknown_building(last_answer, unknown_ids):
                extras = extras + unknown_ids
            if extras and step < MAX_AGENT_STEPS - 1:
                messages.append({"role": "assistant", "content": last_answer})
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            "Those numbers were not in the tool results: "
                            + ", ".join(extras)
                            + ". Revise the answer using only tool results. If a value is missing, say so."
                        ),
                    }
                )
                continue
            return _finish(session_id, history, memory, message, last_answer, tool_trace)

        assistant_tool_calls = []
        for index, call in enumerate(calls):
            call_id = call.get("id") or f"call_{step}_{index}"
            call["id"] = call_id
            assistant_tool_calls.append(
                {
                    "id": call_id,
                    "type": "function",
                    "function": {
                        "name": call.get("name") or "",
                        "arguments": call.get("arguments")
                        if isinstance(call.get("arguments"), str)
                        else json.dumps(call.get("arguments") or {}),
                    },
                }
            )
        messages.append(
            {
                "role": "assistant",
                "content": content or None,
                "tool_calls": assistant_tool_calls,
            }
        )

        for call in calls:
            name = call.get("name") or ""
            try:
                arguments = parse_arguments(call.get("arguments"))
                parse_error = None
            except ValueError as exc:
                arguments = {}
                parse_error = str(exc)

            signature = json.dumps({"name": name, "arguments": arguments}, sort_keys=True)
            seen_calls[signature] = seen_calls.get(signature, 0) + 1

            if parse_error:
                result = {"ok": False, "error": parse_error}
            elif seen_calls[signature] > 2:
                result = {
                    "ok": False,
                    "error": "Repeated identical tool call blocked. Answer with the results you already have.",
                }
            else:
                result = dispatch(store, name, arguments, allow_create=allow_create)
                memory = update_memory(memory, name, arguments, result)

            compact = compact_result(result)
            evidence_parts.append(compact)
            tool_trace.append({"name": name, "arguments": arguments, "result": result})
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call.get("id"),
                    "content": compact,
                }
            )

        if all(count > 2 for count in seen_calls.values()) and seen_calls:
            messages.append(
                {
                    "role": "user",
                    "content": "Stop calling tools and answer from the results already returned.",
                }
            )

    fallback = last_answer or (
        "I reached the step limit before finishing. "
        "Please ask a narrower question. Tool results so far are available in the trace."
    )
    return _finish(session_id, history, memory, message, fallback, tool_trace)


def _finish(
    session_id: str,
    history: list[dict],
    memory: dict,
    message: str,
    answer: str,
    tool_trace: list[dict],
) -> dict:
    history = list(history)
    history.append({"role": "user", "content": message})
    history.append({"role": "assistant", "content": answer})
    save_session(session_id, trim_history(history), memory)
    return {
        "session_id": session_id,
        "answer": answer,
        "tool_calls": [
            {"name": item["name"], "arguments": item["arguments"]} for item in tool_trace
        ],
        "tool_trace": tool_trace,
    }
