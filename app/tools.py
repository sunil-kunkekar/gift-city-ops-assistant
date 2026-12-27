from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from typing import Any

from app.data_store import METRIC_UNITS, DataStore, iso, parse_datetime
from app.db import insert_work_order, list_work_orders

TOOL_DEFINITIONS = [
    {
        "type": "function",
        "function": {
            "name": "lookup_building",
            "description": "Look up a building by id, name, or type. Use query='all' to list buildings.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "GIFT-D1, Tower 2, data centre, or all"}
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "query_readings",
            "description": "Summarise sensor readings. Use aggregation=sum for totals. Use building_id=all to compare buildings.",
            "parameters": {
                "type": "object",
                "properties": {
                    "building_id": {"type": "string"},
                    "metric": {"type": "string", "description": "energy_kwh, water_kl, chw_supply_temp_c, or pm25_ugm3"},
                    "start": {"type": "string"},
                    "end": {"type": "string"},
                    "aggregation": {"type": "string", "description": "summary, sum, or series"},
                },
                "required": ["metric", "start", "end"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_sops",
            "description": "Search SOPs and return the matching procedure text.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "chilled water, leak, PM2.5, after-hours energy, or SOP id"}
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "check_sop",
            "description": "Apply SOP rules to the readings and return findings with numbers.",
            "parameters": {
                "type": "object",
                "properties": {
                    "topic": {"type": "string", "description": "chilled_water, water_leak, indoor_air, after_hours_energy, or all"},
                    "building_id": {"type": "string"},
                    "start": {"type": "string"},
                    "end": {"type": "string"},
                },
                "required": ["topic"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_work_order",
            "description": "Create a work order only when the operator asks to raise one.",
            "parameters": {
                "type": "object",
                "properties": {
                    "building_id": {"type": "string"},
                    "priority": {"type": "string", "description": "P1, P2, or P3"},
                    "assigned_team": {"type": "string"},
                    "title": {"type": "string"},
                    "description": {"type": "string"},
                    "sop_id": {"type": "string"},
                },
                "required": ["building_id", "priority", "title", "description"],
            },
        },
    },
]

KNOWN_TOOLS = {item["function"]["name"] for item in TOOL_DEFINITIONS}


class ToolError(Exception):
    pass


def _ok(payload: dict) -> dict:
    payload.setdefault("ok", True)
    return payload


def _err(message: str, **extra: Any) -> dict:
    return {"ok": False, "error": message, **extra}


def _round(value: float, digits: int = 2) -> float:
    return round(float(value), digits)


def lookup_building(store: DataStore, query: str) -> dict:
    if query is None or str(query).strip() == "":
        return _err("query is required")
    text = str(query).strip()
    if text.lower() in {"all", "*", "list"}:
        return _ok(
            {
                "buildings": [
                    {
                        "building_id": b["building_id"],
                        "name": b["name"],
                        "type": b["type"],
                        "facility_manager": b["facility_manager"],
                    }
                    for b in store.buildings
                ]
            }
        )
    building = store.resolve_building(text)
    if not building:
        return _err(
            f"No building matches '{text}'.",
            known_buildings=[
                {"building_id": b["building_id"], "name": b["name"], "type": b["type"]}
                for b in store.buildings
            ],
        )
    return _ok({"building": building})


def _parse_window(start: str | None, end: str | None, store: DataStore) -> tuple[datetime, datetime]:
    start_dt = parse_datetime(start, end_of_day=False) if start else store.coverage_start
    end_dt = parse_datetime(end, end_of_day=True) if end else store.coverage_end
    if start_dt is None or end_dt is None:
        raise ToolError("start and end are required")
    if end_dt < start_dt:
        raise ToolError("end is before start")
    return start_dt, end_dt


def _stats(values: list[float]) -> dict:
    return {
        "count": len(values),
        "sum": _round(sum(values), 2),
        "min": _round(min(values), 2),
        "max": _round(max(values), 2),
        "mean": _round(sum(values) / len(values), 2),
    }


def query_readings(
    store: DataStore,
    metric: str,
    start: str,
    end: str,
    building_id: str | None = None,
    aggregation: str | None = "summary",
) -> dict:
    resolved_metric = store.resolve_metric(metric)
    if not resolved_metric:
        return _err(
            f"Unknown metric '{metric}'.",
            known_metrics=list(METRIC_UNITS),
        )

    building = None
    resolved_id = None
    if building_id and str(building_id).strip().lower() not in {"", "all", "*"}:
        building = store.resolve_building(str(building_id))
        if not building:
            return _err(
                f"No building matches '{building_id}'.",
                known_buildings=[b["building_id"] for b in store.buildings],
            )
        resolved_id = building["building_id"]

    try:
        start_dt, end_dt = _parse_window(start, end, store)
    except (ToolError, ValueError) as exc:
        return _err(str(exc))

    coverage = {
        "data_start": iso(store.coverage_start),
        "data_end": iso(store.coverage_end),
    }
    rows = store.filter_readings(resolved_id, resolved_metric, start_dt, end_dt)
    if not rows:
        return _ok(
            {
                "found": False,
                "building_id": resolved_id,
                "metric": resolved_metric,
                "unit": METRIC_UNITS[resolved_metric],
                "start": iso(start_dt),
                "end": iso(end_dt),
                "message": "No readings exist for that building, metric, and time window.",
                **coverage,
            }
        )

    agg = (aggregation or "summary").strip().lower()
    hours = (end_dt - start_dt).total_seconds() / 3600.0

    def summarise(subset: list) -> dict:
        values = [r.value for r in subset]
        peak = max(subset, key=lambda r: r.value)
        trough = min(subset, key=lambda r: r.value)
        payload = {
            "building_id": subset[0].building_id,
            "metric": resolved_metric,
            "unit": METRIC_UNITS[resolved_metric],
            **_stats(values),
            "peak_value": _round(peak.value, 2),
            "peak_at": iso(peak.timestamp),
            "lowest_value": _round(trough.value, 2),
            "lowest_at": iso(trough.timestamp),
        }
        if resolved_metric == "chw_supply_temp_c":
            payload["hours_above_7_5"] = sum(1 for v in values if v > 7.5)
            payload["hours_above_9_0"] = sum(1 for v in values if v > 9.0)
        if resolved_metric == "pm25_ugm3":
            payload["hours_above_60"] = sum(1 for v in values if v > 60)
            payload["hours_above_100"] = sum(1 for v in values if v > 100)
            payload["hours_above_150"] = sum(1 for v in values if v > 150)
        if resolved_metric == "water_kl":
            payload["hours_above_1_0"] = sum(1 for v in values if v > 1.0)
        return payload

    if resolved_id:
        summary = summarise(rows)
        result = {
            "found": True,
            "start": iso(start_dt),
            "end": iso(end_dt),
            "aggregation": agg,
            **summary,
            **coverage,
        }
        if agg == "series":
            if hours > 24:
                result["series_omitted"] = True
                result["note"] = "Window is longer than 24 hours, so hourly rows were omitted. Use the summary."
            else:
                result["series"] = [
                    {"timestamp": iso(r.timestamp), "value": _round(r.value, 2)} for r in rows
                ]
        return _ok(result)

    by_building: dict[str, list] = {}
    for row in rows:
        by_building.setdefault(row.building_id, []).append(row)
    summaries = [summarise(subset) for subset in by_building.values()]
    worst = max(rows, key=lambda r: r.value)
    best = min(rows, key=lambda r: r.value)
    return _ok(
        {
            "found": True,
            "building_id": "all",
            "metric": resolved_metric,
            "unit": METRIC_UNITS[resolved_metric],
            "start": iso(start_dt),
            "end": iso(end_dt),
            "aggregation": "summary",
            "buildings": summaries,
            "highest_value": _round(worst.value, 2),
            "highest_at": iso(worst.timestamp),
            "highest_building_id": worst.building_id,
            "lowest_value": _round(best.value, 2),
            "lowest_at": iso(best.timestamp),
            "lowest_building_id": best.building_id,
            **coverage,
        }
    )


def search_sops(store: DataStore, query: str) -> dict:
    if not query or not str(query).strip():
        return _err("query is required")
    text = str(query).strip().lower()
    scored = []
    for sop in store.sops:
        blob = f"{sop['sop_id']} {sop['title']} {sop['text']}".lower()
        score = 0
        if text in blob:
            score += 5
        for token in re.findall(r"[a-z0-9\-\.]+", text):
            if token in blob:
                score += 1
        aliases = {
            "chilled": "sop-h02",
            "chiller": "sop-h02",
            "chw": "sop-h02",
            "temperature": "sop-h02",
            "leak": "sop-w01",
            "water": "sop-w01",
            "pm2.5": "sop-a03",
            "pm25": "sop-a03",
            "air": "sop-a03",
            "energy": "sop-e04",
            "overnight": "sop-e04",
            "after-hours": "sop-e04",
            "after hours": "sop-e04",
        }
        for alias, sop_id in aliases.items():
            if alias in text and sop["sop_id"].lower() == sop_id:
                score += 4
        if score:
            scored.append((score, sop))
    scored.sort(key=lambda item: item[0], reverse=True)
    if not scored:
        return _ok(
            {
                "matches": [],
                "message": "No SOP matched that query.",
                "available": [{"sop_id": s["sop_id"], "title": s["title"]} for s in store.sops],
            }
        )
    matches = [
        {"sop_id": sop["sop_id"], "title": sop["title"], "text": sop["text"]}
        for _, sop in scored[:2]
    ]
    return _ok({"matches": matches})


def _topic_key(topic: str) -> str:
    text = (topic or "all").strip().lower()
    if text in {"all", "*"}:
        return "all"
    if any(word in text for word in ["chill", "chw", "h02", "temperature"]):
        return "chilled_water"
    if any(word in text for word in ["leak", "w01", "water"]):
        return "water_leak"
    if any(word in text for word in ["air", "pm", "a03"]):
        return "indoor_air"
    if any(word in text for word in ["energy", "overnight", "after", "e04"]):
        return "after_hours_energy"
    return text


def _consecutive_runs(rows: list, predicate) -> list[list]:
    runs: list[list] = []
    current: list = []
    prev_ts = None
    for row in rows:
        if predicate(row):
            if prev_ts and row.timestamp - prev_ts == timedelta(hours=1) and current:
                current.append(row)
            else:
                if current:
                    runs.append(current)
                current = [row]
            prev_ts = row.timestamp
        else:
            if current:
                runs.append(current)
            current = []
            prev_ts = None
    if current:
        runs.append(current)
    return runs


def _check_chilled_water(store: DataStore, building: dict, start: datetime, end: datetime) -> list[dict]:
    rows = store.filter_readings(building["building_id"], "chw_supply_temp_c", start, end)
    if not rows:
        return []
    findings = []
    above_9 = [r for r in rows if r.value > 9.0]
    band = [r for r in rows if 7.5 < r.value <= 9.0]
    if above_9:
        peak = max(above_9, key=lambda r: r.value)
        is_dc = building["type"] == "data centre"
        findings.append(
            {
                "sop_id": "SOP-H02",
                "building_id": building["building_id"],
                "severity": "P1" if is_dc else "P2",
                "issue": "Chilled-water supply temperature went above 9.0 °C.",
                "hours_above_9_0": len(above_9),
                "peak_temperature_c": _round(peak.value, 2),
                "peak_at": iso(peak.timestamp),
                "first_at": iso(min(above_9, key=lambda r: r.timestamp).timestamp),
                "last_at": iso(max(above_9, key=lambda r: r.timestamp).timestamp),
                "assigned_team": building["hvac_team"],
                "notify_facility_manager": is_dc,
                "work_order_needed": True,
                "readings": [
                    {"timestamp": iso(r.timestamp), "value": _round(r.value, 2)} for r in above_9
                ],
            }
        )
    if band:
        runs = _consecutive_runs(rows, lambda r: 7.5 < r.value <= 9.0)
        long_runs = [run for run in runs if len(run) >= 3]
        peak = max(band, key=lambda r: r.value)
        findings.append(
            {
                "sop_id": "SOP-H02",
                "building_id": building["building_id"],
                "severity": "P3" if long_runs else "monitor",
                "issue": "Chilled-water supply temperature was between 7.5 and 9.0 °C.",
                "hours_in_band": len(band),
                "peak_temperature_c": _round(peak.value, 2),
                "peak_at": iso(peak.timestamp),
                "longest_run_hours": max(len(run) for run in runs),
                "assigned_team": building["hvac_team"],
                "work_order_needed": bool(long_runs),
                "readings": [
                    {"timestamp": iso(r.timestamp), "value": _round(r.value, 2)} for r in band
                ],
            }
        )
    if not findings:
        peak = max(rows, key=lambda r: r.value)
        findings.append(
            {
                "sop_id": "SOP-H02",
                "building_id": building["building_id"],
                "severity": "normal",
                "issue": "Chilled-water supply temperature stayed within 6.0 to 7.5 °C, or did not cross SOP thresholds.",
                "peak_temperature_c": _round(peak.value, 2),
                "peak_at": iso(peak.timestamp),
                "work_order_needed": False,
            }
        )
    return findings


def _check_water_leak(store: DataStore, building: dict, start: datetime, end: datetime) -> list[dict]:
    if building["type"] == "residential":
        return [
            {
                "sop_id": "SOP-W01",
                "building_id": building["building_id"],
                "severity": "excluded",
                "issue": "Residential buildings are excluded from the night-flow leak rule.",
                "work_order_needed": False,
            }
        ]
    rows = store.filter_readings(building["building_id"], "water_kl", start, end)
    night_rows = [r for r in rows if 0 <= r.timestamp.hour < 6]
    runs = [run for run in _consecutive_runs(night_rows, lambda r: r.value > 1.0) if len(run) >= 2]
    findings = []
    for run in runs:
        peak = max(run, key=lambda r: r.value)
        findings.append(
            {
                "sop_id": "SOP-W01",
                "building_id": building["building_id"],
                "severity": "P1",
                "issue": "Night-time water flow stayed above 1.0 kl/h for 2 or more consecutive hours.",
                "start_at": iso(run[0].timestamp),
                "end_at": iso(run[-1].timestamp),
                "hours": len(run),
                "peak_flow_kl_h": _round(peak.value, 2),
                "peak_at": iso(peak.timestamp),
                "above_3_0": peak.value > 3.0,
                "assigned_team": building["plumbing_team"],
                "work_order_needed": True,
            }
        )
    return findings


def _check_indoor_air(store: DataStore, building: dict, start: datetime, end: datetime) -> list[dict]:
    rows = store.filter_readings(building["building_id"], "pm25_ugm3", start, end)
    if not rows:
        return []
    findings = []
    peak = max(rows, key=lambda r: r.value)
    high_runs = [run for run in _consecutive_runs(rows, lambda r: r.value > 100) if len(run) >= 2]
    advisory = [r for r in rows if 60 <= r.value <= 100]
    if high_runs:
        run = max(high_runs, key=len)
        findings.append(
            {
                "sop_id": "SOP-A03",
                "building_id": building["building_id"],
                "severity": "P2",
                "issue": "Indoor PM2.5 stayed above 100 µg/m³ for 2 or more consecutive hours.",
                "start_at": iso(run[0].timestamp),
                "end_at": iso(run[-1].timestamp),
                "hours": len(run),
                "peak_pm25": _round(peak.value, 2),
                "peak_at": iso(peak.timestamp),
                "above_150": peak.value > 150,
                "assigned_team": building["hvac_team"],
                "notify_facility_manager": peak.value > 150,
                "work_order_needed": True,
            }
        )
    elif advisory:
        findings.append(
            {
                "sop_id": "SOP-A03",
                "building_id": building["building_id"],
                "severity": "advisory",
                "issue": "Indoor PM2.5 was in the 60 to 100 advisory band.",
                "hours_in_band": len(advisory),
                "peak_pm25": _round(peak.value, 2),
                "peak_at": iso(peak.timestamp),
                "work_order_needed": False,
            }
        )
    return findings


def _weekday_daytime_average(store: DataStore, building_id: str) -> float:
    rows = store.series(building_id, "energy_kwh")
    values = [
        r.value
        for r in rows
        if r.timestamp.weekday() < 5 and 8 <= r.timestamp.hour < 20
    ]
    if not values:
        return 0.0
    return sum(values) / len(values)


def _check_after_hours_energy(store: DataStore, building: dict, start: datetime, end: datetime) -> list[dict]:
    if building["type"] != "commercial office":
        return []
    daytime_avg = _weekday_daytime_average(store, building["building_id"])
    threshold = 0.45 * daytime_avg
    rows = store.filter_readings(building["building_id"], "energy_kwh", start, end)
    after = [r for r in rows if r.timestamp.hour >= 20 or r.timestamp.hour < 6]
    runs = [run for run in _consecutive_runs(after, lambda r: r.value > threshold) if len(run) >= 4]
    findings = []
    for run in runs:
        avg_after = sum(r.value for r in run) / len(run)
        findings.append(
            {
                "sop_id": "SOP-E04",
                "building_id": building["building_id"],
                "severity": "P3",
                "issue": "Office energy stayed above 45% of weekday daytime average for 4 or more after-hours hours.",
                "start_at": iso(run[0].timestamp),
                "end_at": iso(run[-1].timestamp),
                "hours": len(run),
                "weekday_daytime_avg_kwh": _round(daytime_avg, 2),
                "threshold_kwh": _round(threshold, 2),
                "avg_after_hours_kwh": _round(avg_after, 2),
                "pct_of_daytime": _round(100.0 * avg_after / daytime_avg, 1),
                "assigned_team": building["hvac_team"],
                "work_order_needed": True,
            }
        )
    return findings


def check_sop(
    store: DataStore,
    topic: str,
    building_id: str | None = None,
    start: str | None = None,
    end: str | None = None,
) -> dict:
    key = _topic_key(topic)
    if key not in {"all", "chilled_water", "water_leak", "indoor_air", "after_hours_energy"}:
        return _err(
            f"Unknown topic '{topic}'.",
            known_topics=["chilled_water", "water_leak", "indoor_air", "after_hours_energy", "all"],
        )
    buildings = store.buildings
    if building_id and str(building_id).strip().lower() not in {"", "all", "*"}:
        building = store.resolve_building(str(building_id))
        if not building:
            return _err(
                f"No building matches '{building_id}'.",
                known_buildings=[b["building_id"] for b in store.buildings],
            )
        buildings = [building]
    try:
        start_dt, end_dt = _parse_window(start, end, store)
    except (ToolError, ValueError) as exc:
        return _err(str(exc))

    in_range = store.filter_readings(None, None, start_dt, end_dt)
    if not in_range:
        return _ok(
            {
                "found": False,
                "start": iso(start_dt),
                "end": iso(end_dt),
                "message": "No readings exist in that time window.",
                "data_start": iso(store.coverage_start),
                "data_end": iso(store.coverage_end),
                "findings": [],
            }
        )

    findings: list[dict] = []
    checkers = {
        "chilled_water": _check_chilled_water,
        "water_leak": _check_water_leak,
        "indoor_air": _check_indoor_air,
        "after_hours_energy": _check_after_hours_energy,
    }
    selected = list(checkers) if key == "all" else [key]
    for building in buildings:
        for name in selected:
            findings.extend(checkers[name](store, building, start_dt, end_dt))

    actionable = [f for f in findings if f.get("work_order_needed")]
    return _ok(
        {
            "found": True,
            "topic": key,
            "start": iso(start_dt),
            "end": iso(end_dt),
            "findings": findings,
            "actionable_count": len(actionable),
        }
    )


def create_work_order(
    store: DataStore,
    building_id: str,
    priority: str,
    title: str,
    description: str,
    assigned_team: str | None = None,
    sop_id: str | None = None,
    allow_create: bool = False,
) -> dict:
    if not allow_create:
        return _err(
            "Work orders are created only when the operator explicitly asks to raise one."
        )
    building = store.resolve_building(building_id)
    if not building:
        return _err(f"No building matches '{building_id}'.")
    pri = str(priority or "").strip().upper()
    if pri not in {"P1", "P2", "P3"}:
        return _err("priority must be P1, P2, or P3")
    if not title or not description:
        return _err("title and description are required")

    team = (assigned_team or "").strip()
    valid_teams = {building["hvac_team"], building["plumbing_team"]}
    if not team:
        if sop_id and str(sop_id).upper() == "SOP-W01":
            team = building["plumbing_team"]
        else:
            team = building["hvac_team"]
    if team not in valid_teams:
        return _err(
            f"assigned_team must be one of {sorted(valid_teams)} for {building['building_id']}"
        )

    row = insert_work_order(
        {
            "building_id": building["building_id"],
            "building_name": building["name"],
            "sop_id": sop_id,
            "priority": pri,
            "assigned_team": team,
            "title": title.strip(),
            "description": description.strip(),
        }
    )
    return _ok({"work_order": row})


def dispatch(store: DataStore, name: str, arguments: dict, allow_create: bool = False) -> dict:
    if name not in KNOWN_TOOLS:
        return _err(
            f"Unknown tool '{name}'.",
            known_tools=sorted(KNOWN_TOOLS),
        )
    if not isinstance(arguments, dict):
        return _err("Tool arguments must be a JSON object.")
    try:
        if name == "lookup_building":
            return lookup_building(store, arguments.get("query"))
        if name == "query_readings":
            return query_readings(
                store,
                metric=arguments.get("metric"),
                start=arguments.get("start"),
                end=arguments.get("end"),
                building_id=arguments.get("building_id"),
                aggregation=arguments.get("aggregation", "summary"),
            )
        if name == "search_sops":
            return search_sops(store, arguments.get("query"))
        if name == "check_sop":
            return check_sop(
                store,
                topic=arguments.get("topic", "all"),
                building_id=arguments.get("building_id"),
                start=arguments.get("start"),
                end=arguments.get("end"),
            )
        if name == "create_work_order":
            return create_work_order(
                store,
                building_id=arguments.get("building_id"),
                priority=arguments.get("priority"),
                title=arguments.get("title"),
                description=arguments.get("description"),
                assigned_team=arguments.get("assigned_team"),
                sop_id=arguments.get("sop_id"),
                allow_create=allow_create,
            )
    except TypeError as exc:
        return _err(f"Wrong arguments for {name}: {exc}")
    except Exception as exc:  # noqa: BLE001
        return _err(f"Tool {name} failed: {exc}")
    return _err(f"Unhandled tool '{name}'")


def compact_result(result: dict, limit: int = 1800) -> str:
    slim = json.loads(json.dumps(result, ensure_ascii=False))
    findings = slim.get("findings")
    if isinstance(findings, list):
        for item in findings:
            if isinstance(item, dict):
                item.pop("readings", None)
    text = json.dumps(slim, ensure_ascii=False)
    if len(text) <= limit:
        return text
    return text[: limit - 20] + "...[truncated]"


def get_work_orders() -> list[dict]:
    return list_work_orders()
