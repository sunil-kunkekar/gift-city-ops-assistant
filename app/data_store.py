from __future__ import annotations

import csv
import json
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.config import DATA_DIR

IST = timezone(timedelta(hours=5, minutes=30))

METRIC_UNITS = {
    "energy_kwh": "kWh per hour",
    "water_kl": "kilolitres per hour",
    "chw_supply_temp_c": "°C",
    "pm25_ugm3": "µg/m³",
}

METRIC_ALIASES = {
    "energy_kwh": "energy_kwh",
    "energy": "energy_kwh",
    "electricity": "energy_kwh",
    "power": "energy_kwh",
    "kwh": "energy_kwh",
    "water_kl": "water_kl",
    "water": "water_kl",
    "water flow": "water_kl",
    "kl": "water_kl",
    "chw_supply_temp_c": "chw_supply_temp_c",
    "chw": "chw_supply_temp_c",
    "chilled water": "chw_supply_temp_c",
    "chilled-water": "chw_supply_temp_c",
    "chilled water temperature": "chw_supply_temp_c",
    "supply temperature": "chw_supply_temp_c",
    "temperature": "chw_supply_temp_c",
    "pm25_ugm3": "pm25_ugm3",
    "pm25": "pm25_ugm3",
    "pm2.5": "pm25_ugm3",
    "pm 2.5": "pm25_ugm3",
    "indoor air": "pm25_ugm3",
    "air quality": "pm25_ugm3",
}

BUILDING_ALIASES = {
    "gift-t1": "GIFT-T1",
    "t1": "GIFT-T1",
    "tower 1": "GIFT-T1",
    "tower1": "GIFT-T1",
    "gift-t2": "GIFT-T2",
    "t2": "GIFT-T2",
    "tower 2": "GIFT-T2",
    "tower2": "GIFT-T2",
    "gift-r1": "GIFT-R1",
    "r1": "GIFT-R1",
    "riverfront": "GIFT-R1",
    "riverfront residences": "GIFT-R1",
    "residences": "GIFT-R1",
    "residential": "GIFT-R1",
    "gift-d1": "GIFT-D1",
    "d1": "GIFT-D1",
    "data centre": "GIFT-D1",
    "data center": "GIFT-D1",
    "datacentre": "GIFT-D1",
    "datacenter": "GIFT-D1",
    "data centre 1": "GIFT-D1",
    "data center 1": "GIFT-D1",
}

MONTHS = {
    "january": 1,
    "february": 2,
    "march": 3,
    "april": 4,
    "may": 5,
    "june": 6,
    "july": 7,
    "august": 8,
    "september": 9,
    "october": 10,
    "november": 11,
    "december": 12,
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "sept": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}


@dataclass(frozen=True)
class Reading:
    timestamp: datetime
    building_id: str
    metric: str
    value: float


class DataStore:
    def __init__(self, data_dir: Path | None = None) -> None:
        self.data_dir = Path(data_dir or DATA_DIR)
        self.buildings = self._load_buildings()
        self.buildings_by_id = {b["building_id"]: b for b in self.buildings}
        self.readings = self._load_readings()
        self.sops = self._load_sops()
        self.coverage_start = min(r.timestamp for r in self.readings)
        self.coverage_end = max(r.timestamp for r in self.readings)
        self._index: dict[tuple[str, str], list[Reading]] = defaultdict(list)
        for reading in self.readings:
            self._index[(reading.building_id, reading.metric)].append(reading)
        for key in self._index:
            self._index[key].sort(key=lambda item: item.timestamp)

    def _load_buildings(self) -> list[dict]:
        path = self.data_dir / "buildings.json"
        return json.loads(path.read_text(encoding="utf-8"))

    def _load_readings(self) -> list[Reading]:
        path = self.data_dir / "readings.csv"
        rows: list[Reading] = []
        with path.open(encoding="utf-8", newline="") as handle:
            for row in csv.DictReader(handle):
                rows.append(
                    Reading(
                        timestamp=datetime.fromisoformat(row["timestamp"]),
                        building_id=row["building_id"],
                        metric=row["metric"],
                        value=float(row["value"]),
                    )
                )
        return rows

    def _load_sops(self) -> list[dict]:
        sops = []
        for path in sorted((self.data_dir / "sops").glob("*.md")):
            text = path.read_text(encoding="utf-8")
            first = text.splitlines()[0] if text.splitlines() else path.stem
            sop_id = first.split(":")[0].replace("#", "").strip()
            title = first.replace("#", "").strip()
            sops.append(
                {
                    "sop_id": sop_id,
                    "title": title,
                    "filename": path.name,
                    "text": text.strip(),
                }
            )
        return sops

    def resolve_building(self, query: str | None) -> dict | None:
        if query is None:
            return None
        raw = str(query).strip()
        if not raw:
            return None
        if raw.upper() in self.buildings_by_id:
            return self.buildings_by_id[raw.upper()]
        key = re.sub(r"\s+", " ", raw.lower())
        if key in BUILDING_ALIASES:
            return self.buildings_by_id[BUILDING_ALIASES[key]]
        for building in self.buildings:
            hay = " ".join(
                [
                    building["building_id"],
                    building["name"],
                    building["type"],
                    building["facility_manager"],
                ]
            ).lower()
            if key in hay or hay in key:
                return building
        return None

    def resolve_metric(self, metric: str | None) -> str | None:
        if metric is None:
            return None
        key = str(metric).strip().lower()
        return METRIC_ALIASES.get(key)

    def series(self, building_id: str, metric: str) -> list[Reading]:
        return list(self._index.get((building_id, metric), []))

    def filter_readings(
        self,
        building_id: str | None,
        metric: str | None,
        start: datetime | None,
        end: datetime | None,
    ) -> list[Reading]:
        rows = self.readings
        if building_id:
            rows = [r for r in rows if r.building_id == building_id]
        if metric:
            rows = [r for r in rows if r.metric == metric]
        if start:
            rows = [r for r in rows if r.timestamp >= start]
        if end:
            rows = [r for r in rows if r.timestamp <= end]
        return rows


def parse_datetime(value: str | None, end_of_day: bool = False) -> datetime | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None

    iso = text.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(iso)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=IST)
        if end_of_day and parsed.hour == 0 and parsed.minute == 0 and "T" not in text and " " not in text:
            parsed = parsed.replace(hour=23, minute=0)
        return parsed
    except ValueError:
        pass

    week = re.search(
        r"week of\s+(\d{1,2})\s+([A-Za-z]+)(?:\s+(\d{4}))?",
        text,
        flags=re.IGNORECASE,
    )
    if week:
        day = int(week.group(1))
        month = MONTHS[week.group(2).lower()]
        year = int(week.group(3) or 2026)
        start = datetime(year, month, day, tzinfo=IST)
        if end_of_day:
            return start + timedelta(days=6, hours=23)
        return start

    slash = re.fullmatch(r"(\d{1,2})[/-](\d{1,2})[/-](\d{4})", text)
    if slash:
        day = int(slash.group(1))
        month = int(slash.group(2))
        year = int(slash.group(3))
        hour = 23 if end_of_day else 0
        return datetime(year, month, day, hour, tzinfo=IST)

    named = re.search(
        r"(\d{1,2})\s+([A-Za-z]+)(?:\s+(\d{4}))?",
        text,
        flags=re.IGNORECASE,
    )
    if named and named.group(2).lower() in MONTHS:
        day = int(named.group(1))
        month = MONTHS[named.group(2).lower()]
        year = int(named.group(3) or 2026)
        hour = 23 if end_of_day else 0
        return datetime(year, month, day, hour, tzinfo=IST)

    named_md = re.search(
        r"([A-Za-z]+)\s+(\d{1,2})(?:,?\s+(\d{4}))?",
        text,
        flags=re.IGNORECASE,
    )
    if named_md and named_md.group(1).lower() in MONTHS:
        month = MONTHS[named_md.group(1).lower()]
        day = int(named_md.group(2))
        year = int(named_md.group(3) or 2026)
        hour = 23 if end_of_day else 0
        return datetime(year, month, day, hour, tzinfo=IST)

    raise ValueError(f"Could not parse date or time: {value}")


def iso(dt: datetime) -> str:
    return dt.isoformat()
