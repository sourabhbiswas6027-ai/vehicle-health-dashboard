"""Tests for SessionTracker, RollingBuffer, distance, RPM bands, fuel estimates, and reset."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from backend.models import SensorQuality, SensorReading, SourceType, TelemetryFrame
from backend.providers.base import SENSOR_METADATA
from backend.session import RollingBuffer, SessionTracker


def make_frame(
    ts: float,
    *,
    speed: float | None = 0.0,
    rpm: float | None = 0.0,
    airflow: float | None = None,
    fuel_cons: float | None = None,
    coolant: float | None = 90.0,
) -> TelemetryFrame:
    sensors = {}
    values = {
        "speed_kmh": speed,
        "rpm": rpm,
        "coolant_temp_c": coolant,
        "intake_air_temp_c": 35.0,
        "engine_load_pct": 30.0,
        "throttle_pct": 20.0,
        "battery_voltage_v": 14.1,
        "fuel_level_pct": 65.0,
        "fuel_consumption_l_per_100km": fuel_cons,
        "turbo_boost_bar": 0.1,
        "airflow_g_s": airflow,
    }
    for key, val in values.items():
        meta = SENSOR_METADATA[key]
        sensors[key] = SensorReading(
            key=key,
            label=meta["label"],
            unit=meta["unit"],
            value=val,
            available=val is not None,
            quality=SensorQuality.GOOD if val is not None else SensorQuality.UNAVAILABLE,
        )
    return TelemetryFrame(
        timestamp=ts,
        iso_timestamp=datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(),
        source_type=SourceType.SIMULATED,
        sensors=sensors,
    )


def test_estimated_distance_and_averages():
    tracker = SessionTracker(max_gap_seconds=3.5)
    # 36 km/h = 0.01 km/s -> over 10 seconds = 0.10 km
    for i in range(11):
        tracker.record_frame(make_frame(1000.0 + i, speed=36.0, rpm=2200.0, airflow=10.0))

    stats = tracker.snapshot(now=1010.0)
    assert stats.active is True
    assert stats.session_duration_s == pytest.approx(10.0)
    assert stats.estimated_distance_km == pytest.approx(0.1, abs=0.002)
    assert stats.avg_speed_kmh == pytest.approx(36.0)
    assert stats.max_speed_kmh == pytest.approx(36.0)
    assert stats.avg_rpm == pytest.approx(2200.0)
    assert stats.max_rpm == pytest.approx(2200.0)
    assert stats.estimated_fuel_used_l is not None and stats.estimated_fuel_used_l > 0


def test_gap_excluded_from_distance_and_tracked_as_interruption():
    tracker = SessionTracker(max_gap_seconds=3.5)
    tracker.record_frame(make_frame(1000.0, speed=72.0, rpm=2400.0, airflow=15.0))
    tracker.record_frame(make_frame(1001.0, speed=72.0, rpm=2400.0, airflow=15.0))  # +0.02 km
    # Simulate a 10-second connection dropout
    tracker.record_missing(1005.0, gap_seconds=1.0)
    tracker.record_frame(make_frame(1011.0, speed=72.0, rpm=2400.0, airflow=15.0))  # gap excluded
    tracker.record_frame(make_frame(1012.0, speed=72.0, rpm=2400.0, airflow=15.0))  # +0.02 km

    stats = tracker.snapshot(now=1012.0)
    assert stats.estimated_distance_km == pytest.approx(0.04, abs=0.002)
    assert stats.interrupted_seconds == pytest.approx(10.0)
    assert stats.missing_samples == 1


def test_idle_duration_and_rpm_bands():
    tracker = SessionTracker(max_gap_seconds=3.5)
    # 5 seconds idle at 800 RPM
    for i in range(6):
        tracker.record_frame(make_frame(2000.0 + i, speed=0.0, rpm=800.0))
    # 4 seconds in 3000-4500 band
    for i in range(1, 5):
        tracker.record_frame(make_frame(2005.0 + i, speed=60.0, rpm=3500.0))

    stats = tracker.snapshot(now=2009.0)
    assert stats.idle_duration_s == pytest.approx(5.0)
    band_map = {b.label: b.seconds for b in stats.rpm_bands}
    assert band_map["Under 1000 RPM"] == pytest.approx(5.0)
    assert band_map["3000–4500 RPM"] == pytest.approx(4.0)


def test_fuel_estimate_unavailable_without_sufficient_data():
    tracker = SessionTracker()
    tracker.record_frame(make_frame(100.0, speed=40.0, rpm=1800.0, airflow=None, fuel_cons=None))
    tracker.record_frame(make_frame(101.0, speed=40.0, rpm=1800.0, airflow=None, fuel_cons=None))
    tracker.record_frame(make_frame(102.0, speed=40.0, rpm=1800.0, airflow=None, fuel_cons=None))

    stats = tracker.snapshot(now=102.0)
    assert stats.estimated_fuel_used_l is None
    assert "Insufficient" in stats.fuel_estimate_note


def test_session_reset_clears_everything():
    tracker = SessionTracker()
    tracker.record_frame(make_frame(500.0, speed=50.0, rpm=2500.0, airflow=12.0))
    tracker.record_frame(make_frame(501.0, speed=50.0, rpm=2500.0, airflow=12.0))
    tracker.reset()

    stats = tracker.snapshot(now=502.0)
    assert stats.active is False
    assert stats.session_duration_s == 0.0
    assert stats.estimated_distance_km is None
    assert stats.valid_samples == 0


def test_rolling_buffer_is_bounded():
    buf = RollingBuffer(maxlen=5)
    for i in range(12):
        buf.append(make_frame(1000.0 + i, speed=float(i)))
    assert len(buf) == 5
    pts = buf.points_since()
    assert [p.speed_kmh for p in pts] == [7.0, 8.0, 9.0, 10.0, 11.0]
