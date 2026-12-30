"""Tests for missing readings, unsupported capabilities, stale data, and sustained thresholds."""

from __future__ import annotations

from datetime import datetime, timezone

from backend.health import HealthEvaluator
from backend.models import ConnectionState, SensorQuality, SensorReading, Severity, SourceType, TelemetryFrame
from backend.providers.base import SENSOR_METADATA
from backend.session import SessionTracker


def make_frame(
    ts: float,
    *,
    coolant: float | None = 90.0,
    rpm: float = 2000.0,
    battery: float = 14.1,
    speed: float = 50.0,
):
    raw = {
        "speed_kmh": (speed, True),
        "rpm": (rpm, True),
        "coolant_temp_c": (coolant, True),
        "intake_air_temp_c": (None, True),  # supported, temporarily missing
        "engine_load_pct": (40.0, True),
        "throttle_pct": (25.0, True),
        "battery_voltage_v": (battery, True),
        "fuel_level_pct": (60.0, True),
        "fuel_consumption_l_per_100km": (7.5, True),
        "turbo_boost_bar": (None, False),  # NOT supported by vehicle/provider
        "airflow_g_s": (None, False),  # NOT supported by vehicle/provider
    }
    sensors = {}
    for k, (v, supported) in raw.items():
        m = SENSOR_METADATA[k]
        sensors[k] = SensorReading(
            key=k,
            label=m["label"],
            unit=m["unit"],
            value=v if supported else None,
            available=(v is not None and supported),
            supported=supported,
            quality=SensorQuality.GOOD if (v is not None and supported) else SensorQuality.UNAVAILABLE,
            reason=None if v is not None else ("Missing PID" if supported else "Not supported"),
        )
    return TelemetryFrame(
        timestamp=ts,
        iso_timestamp=datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(),
        source_type=SourceType.SIMULATED,
        sensors=sensors,
    )


def test_stale_and_disconnected_state_transitions():
    tracker = SessionTracker(stale_after_seconds=3.5)
    assert tracker.compute_connection_state(running=False, now=100.0)[0] == ConnectionState.STOPPED
    assert tracker.compute_connection_state(running=True, now=100.0)[0] == ConnectionState.DISCONNECTED

    tracker.record_frame(make_frame(100.0))
    state, age = tracker.compute_connection_state(running=True, now=102.0)
    assert state == ConnectionState.CONNECTED
    assert age == 2.0

    state, age = tracker.compute_connection_state(running=True, now=105.0)
    assert state == ConnectionState.STALE
    assert age == 5.0

    state, age = tracker.compute_connection_state(running=True, now=110.0)
    assert state == ConnectionState.DISCONNECTED
    assert age == 10.0


def test_single_high_coolant_reading_does_not_flag_attention():
    evaluator = HealthEvaluator()
    f1 = make_frame(100.0, coolant=103.0)
    summary = evaluator.evaluate(f1, [f1], ConnectionState.CONNECTED)
    coolant_check = next(c for c in summary.threshold_checks if c.metric == "coolant_temp_c")
    assert coolant_check.status == Severity.NORMAL
    assert coolant_check.sustained_samples == 1

    f2 = make_frame(101.0, coolant=103.5)
    summary2 = evaluator.evaluate(f2, [f1, f2], ConnectionState.CONNECTED)
    coolant_check2 = next(c for c in summary2.threshold_checks if c.metric == "coolant_temp_c")
    assert coolant_check2.status == Severity.NORMAL

    f3 = make_frame(102.0, coolant=104.0)
    summary3 = evaluator.evaluate(f3, [f1, f2, f3], ConnectionState.CONNECTED)
    coolant_check3 = next(c for c in summary3.threshold_checks if c.metric == "coolant_temp_c")
    assert coolant_check3.status == Severity.ATTENTION
    assert summary3.overall_severity == Severity.ATTENTION


def test_missing_vs_unsupported_sensors_reported_accurately():
    evaluator = HealthEvaluator()
    f = make_frame(100.0)
    summary = evaluator.evaluate(f, [f], ConnectionState.CONNECTED)
    assert summary.supported_sensor_count == 9
    assert summary.available_sensor_count == 8
    assert summary.total_sensor_count == 11
    assert summary.missing_sensors == ["Intake Air Temp"]
    assert "Turbo Boost" in summary.unsupported_sensors
    assert "Airflow (MAF)" in summary.unsupported_sensors
