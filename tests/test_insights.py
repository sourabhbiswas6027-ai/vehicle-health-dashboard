"""Tests for deterministic local insights engine, incomplete identity note, and disabled AI stub."""

from __future__ import annotations

from datetime import datetime, timezone

from backend.health import HealthEvaluator
from backend.insights import DisabledAIExplainer, InsightsEngine
from backend.models import (
    ConnectionState,
    DiagnosticCode,
    SensorQuality,
    SensorReading,
    SessionStats,
    Severity,
    SourceType,
    TelemetryFrame,
    VehicleProfile,
)
from backend.providers.base import SENSOR_METADATA


def _frame(ts: float, rpm: float, coolant: float, dtcs=None):
    raw = {
        "speed_kmh": 50.0,
        "rpm": rpm,
        "coolant_temp_c": coolant,
        "intake_air_temp_c": 38.0,
        "engine_load_pct": 40.0,
        "throttle_pct": 30.0,
        "battery_voltage_v": 14.1,
        "fuel_level_pct": 60.0,
        "fuel_consumption_l_per_100km": 7.5,
        "turbo_boost_bar": 0.2,
        "airflow_g_s": 12.0,
    }
    sensors = {
        k: SensorReading(
            key=k,
            label=SENSOR_METADATA[k]["label"],
            unit=SENSOR_METADATA[k]["unit"],
            value=v,
            available=True,
            supported=True,
            quality=SensorQuality.GOOD,
        )
        for k, v in raw.items()
    }
    return TelemetryFrame(
        timestamp=ts,
        iso_timestamp=datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(),
        source_type=SourceType.SIMULATED,
        sensors=sensors,
        dtcs=dtcs or [],
    )


def test_insights_detect_stable_coolant_acceleration_and_incomplete_identity():
    frames = [
        _frame(100.0, 1800.0, 90.0),
        _frame(101.0, 2200.0, 90.4),
        _frame(102.0, 2700.0, 90.8),
        _frame(103.0, 3200.0, 91.0),
        _frame(104.0, 3600.0, 91.1),
    ]
    vehicle = VehicleProfile(
        profile_id="sim_unknown_vehicle",
        connected=True,
        display_name="Unknown Vehicle",
        is_simulated=True,
        identity_complete=False,
    )
    health = HealthEvaluator().evaluate(frames[-1], frames, ConnectionState.CONNECTED)
    session = SessionStats(active=True, session_duration_s=4.0, valid_samples=5)
    payload = InsightsEngine().generate(
        frames[-1],
        frames,
        health,
        session,
        ConnectionState.CONNECTED,
        vehicle=vehicle,
    )

    ids = {item.id for item in payload.items}
    assert "coolant_stable" in ids
    assert "rpm_rising" in ids
    assert "vehicle_identity_incomplete" in ids
    assert "simulated_mode" in ids
    assert payload.external_ai_enabled is False
    assert payload.consent_required is True


def test_insights_standby_says_no_vehicle_connected():
    health = HealthEvaluator().evaluate(None, [], ConnectionState.STOPPED)
    session = SessionStats()
    payload = InsightsEngine().generate(None, [], health, session, ConnectionState.STOPPED)
    assert payload.items[0].title == "No vehicle connected"


def test_insights_include_dtc_and_connection_interruption():
    dtc = DiagnosticCode(
        code="P0171",
        severity=Severity.WARNING,
        title="System Too Lean",
        description="Fuel trim indicates lean condition.",
        guidance="Inspect with a qualified technician.",
    )
    frames = [_frame(100.0 + i, 2200.0, 92.0, dtcs=[dtc]) for i in range(4)]
    health = HealthEvaluator().evaluate(frames[-1], frames, ConnectionState.DISCONNECTED)
    session = SessionStats(active=True, session_duration_s=3.0, valid_samples=4)
    payload = InsightsEngine().generate(frames[-1], frames, health, session, ConnectionState.DISCONNECTED)

    ids = {item.id for item in payload.items}
    assert "dtc_reported" in ids
    assert "connection_lost" in ids
    assert DisabledAIExplainer().explain(payload.items, user_consent_granted=False) is None
