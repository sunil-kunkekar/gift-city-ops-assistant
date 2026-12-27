from app.tools import check_sop, create_work_order, lookup_building, query_readings, search_sops


def test_lookup_data_centre(store):
    result = lookup_building(store, "data centre")
    assert result["ok"] is True
    assert result["building"]["building_id"] == "GIFT-D1"
    assert result["building"]["facility_manager"] == "Vikram Desai"
    assert result["building"]["type"] == "data centre"


def test_lookup_unknown_building(store):
    result = lookup_building(store, "GIFT-X9")
    assert result["ok"] is False
    assert "No building matches" in result["error"]


def test_tower_2_water_total_on_11_december(store):
    result = query_readings(
        store,
        building_id="Tower 2",
        metric="water",
        start="11 December",
        end="11 December",
        aggregation="sum",
    )
    assert result["ok"] is True
    assert result["found"] is True
    assert result["count"] == 24
    assert result["sum"] == 60.13


def test_slash_dates_are_parsed_as_day_month(store):
    result = query_readings(
        store,
        building_id="GIFT-T2",
        metric="water_kl",
        start="11/12/2026",
        end="11/12/2026",
        aggregation="sum",
    )
    assert result["found"] is True
    assert result["sum"] == 60.13


def test_missing_date_returns_no_readings(store):
    result = query_readings(
        store,
        building_id="GIFT-T1",
        metric="energy_kwh",
        start="2026-12-01",
        end="2026-12-01",
    )
    assert result["ok"] is True
    assert result["found"] is False


def test_worst_pm25_across_buildings(store):
    result = query_readings(
        store,
        building_id="all",
        metric="pm25",
        start="2026-12-07",
        end="2026-12-13",
    )
    assert result["highest_building_id"] == "GIFT-R1"
    assert result["highest_value"] == 151
    assert result["highest_at"].startswith("2026-12-09T20:00:00")


def test_search_chiller_sop(store):
    result = search_sops(store, "chilled water")
    assert result["matches"][0]["sop_id"] == "SOP-H02"
    assert "9.0" in result["matches"][0]["text"]


def test_data_centre_chilled_water_finding(store):
    result = check_sop(
        store,
        topic="chilled_water",
        building_id="GIFT-D1",
        start="2026-12-07",
        end="2026-12-13",
    )
    finding = next(f for f in result["findings"] if f.get("hours_above_9_0"))
    assert finding["severity"] == "P1"
    assert finding["peak_temperature_c"] == 11.2
    assert finding["hours_above_9_0"] == 4
    assert finding["assigned_team"] == "HVAC-Critical"


def test_after_hours_energy_tower_1(store):
    result = check_sop(store, topic="after_hours_energy", start="2026-12-07", end="2026-12-13")
    findings = [f for f in result["findings"] if f.get("work_order_needed")]
    assert len(findings) == 1
    assert findings[0]["building_id"] == "GIFT-T1"
    assert findings[0]["hours"] == 10


def test_create_work_order_requires_explicit_ask(store, tmp_db):
    denied = create_work_order(
        store,
        building_id="GIFT-D1",
        priority="P1",
        title="CHW high",
        description="Peak 11.2 C",
        allow_create=False,
    )
    assert denied["ok"] is False

    created = create_work_order(
        store,
        building_id="GIFT-D1",
        priority="P1",
        title="CHW high",
        description="Peak 11.2 C for 4 hours",
        sop_id="SOP-H02",
        allow_create=True,
    )
    assert created["ok"] is True
    assert created["work_order"]["assigned_team"] == "HVAC-Critical"
    assert created["work_order"]["priority"] == "P1"
