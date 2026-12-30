"""Bounded in-memory rolling buffer and gap-aware session statistics tracker.

No data is persisted to disk. Handles missing sensor readings, stale data,
connection interruptions, and automatic session reset when switching vehicles.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Deque, List, Optional, Tuple

from backend.models import (
    ChartPoint,
    ConnectionState,
    RpmBandStats,
    SessionStats,
    TelemetryFrame,
)

# Generic provisional RPM bands for passenger petrol vehicles
RPM_BAND_DEFS: List[Tuple[str, float, Optional[float]]] = [
    ("Under 1000 RPM", 0.0, 1000.0),
    ("1000–2000 RPM", 1000.0, 2000.0),
    ("2000–3000 RPM", 2000.0, 3000.0),
    ("3000–4500 RPM", 3000.0, 4500.0),
    ("4500+ RPM", 4500.0, None),
]

STOICHIOMETRIC_AFR = 14.7
PETROL_DENSITY_G_PER_L = 745.0


@dataclass
class _BufferedSample:
    frame: TelemetryFrame
    chart_point: ChartPoint


class RollingBuffer:
    """Fixed-capacity FIFO buffer holding recent telemetry frames in memory."""

    def __init__(self, maxlen: int = 360) -> None:
        if maxlen <= 0:
            raise ValueError("maxlen must be positive")
        self._items: Deque[_BufferedSample] = deque(maxlen=maxlen)

    @property
    def capacity(self) -> int:
        return self._items.maxlen or 0

    def __len__(self) -> int:
        return len(self._items)

    def append(self, frame: TelemetryFrame) -> None:
        def val(key: str) -> Optional[float]:
            reading = frame.sensors.get(key)
            if reading and reading.available:
                return reading.value
            return None

        point = ChartPoint(
            t=frame.timestamp,
            iso=frame.iso_timestamp,
            speed_kmh=val("speed_kmh"),
            rpm=val("rpm"),
            coolant_temp_c=val("coolant_temp_c"),
            engine_load_pct=val("engine_load_pct"),
            fuel_consumption_l_per_100km=val("fuel_consumption_l_per_100km"),
        )
        self._items.append(_BufferedSample(frame=frame, chart_point=point))

    def clear(self) -> None:
        self._items.clear()

    def latest_frame(self) -> Optional[TelemetryFrame]:
        return self._items[-1].frame if self._items else None

    def frames(self) -> List[TelemetryFrame]:
        return [item.frame for item in self._items]

    def points_since(self, window_seconds: Optional[float] = None, now: Optional[float] = None) -> List[ChartPoint]:
        if not self._items:
            return []
        if window_seconds is None:
            return [item.chart_point for item in self._items]
        ref = self._items[-1].frame.timestamp if now is None else now
        cutoff = ref - window_seconds
        return [item.chart_point for item in self._items if item.chart_point.t >= cutoff]


class SessionTracker:
    """Computes live driving session statistics in memory with gap awareness."""

    def __init__(self, max_gap_seconds: float = 3.5, stale_after_seconds: float = 3.5) -> None:
        self.max_gap_seconds = max_gap_seconds
        self.stale_after_seconds = stale_after_seconds
        self.reset()

    def reset(self) -> None:
        self._active = False
        self._started_ts: Optional[float] = None
        self._started_iso: Optional[str] = None
        self._last_ts: Optional[float] = None
        self._last_valid_frame_ts: Optional[float] = None
        self._last_speed: Optional[float] = None
        self._last_rpm: Optional[float] = None
        self._last_maf: Optional[float] = None
        self._last_fuel_cons: Optional[float] = None

        self._valid_samples = 0
        self._missing_samples = 0
        self._interrupted_seconds = 0.0

        self._distance_km = 0.0
        self._distance_samples = 0

        self._speed_sum = 0.0
        self._speed_count = 0
        self._max_speed: Optional[float] = None

        self._rpm_sum = 0.0
        self._rpm_count = 0
        self._max_rpm: Optional[float] = None

        self._idle_duration_s = 0.0
        self._band_seconds: List[float] = [0.0 for _ in RPM_BAND_DEFS]

        self._fuel_used_l = 0.0
        self._fuel_integral_samples = 0

    def start_if_needed(self, ts: float) -> None:
        if not self._active:
            self._active = True
            self._started_ts = ts
            self._started_iso = datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()

    def _accumulate_rpm_band(self, rpm: float, dt: float) -> None:
        for idx, (_, low, high) in enumerate(RPM_BAND_DEFS):
            if high is None:
                if rpm >= low:
                    self._band_seconds[idx] += dt
                    return
            elif low <= rpm < high:
                self._band_seconds[idx] += dt
                return

    def record_frame(self, frame: TelemetryFrame) -> None:
        """Update session totals using a valid incoming frame."""
        ts = frame.timestamp
        self.start_if_needed(ts)
        self._valid_samples += 1

        speed_reading = frame.sensors.get("speed_kmh")
        rpm_reading = frame.sensors.get("rpm")
        maf_reading = frame.sensors.get("airflow_g_s")
        fuel_cons_reading = frame.sensors.get("fuel_consumption_l_per_100km")

        speed = speed_reading.value if speed_reading and speed_reading.available else None
        rpm = rpm_reading.value if rpm_reading and rpm_reading.available else None
        maf = maf_reading.value if maf_reading and maf_reading.available else None
        fuel_cons = fuel_cons_reading.value if fuel_cons_reading and fuel_cons_reading.available else None

        if speed is not None:
            self._speed_sum += speed
            self._speed_count += 1
            self._max_speed = speed if self._max_speed is None else max(self._max_speed, speed)

        if rpm is not None:
            self._rpm_sum += rpm
            self._rpm_count += 1
            self._max_rpm = rpm if self._max_rpm is None else max(self._max_rpm, rpm)

        if self._last_valid_frame_ts is not None:
            dt = ts - self._last_valid_frame_ts
            if 0.0 < dt <= self.max_gap_seconds:
                if speed is not None and self._last_speed is not None:
                    avg_v = 0.5 * (self._last_speed + speed)
                    self._distance_km += avg_v * (dt / 3600.0)
                    self._distance_samples += 1

                if (
                    speed is not None
                    and rpm is not None
                    and speed < 1.0
                    and 400.0 <= rpm <= 1200.0
                ):
                    self._idle_duration_s += dt

                if rpm is not None and rpm > 0.0:
                    self._accumulate_rpm_band(rpm, dt)

                if maf is not None and self._last_maf is not None and maf >= 0.0 and self._last_maf >= 0.0:
                    avg_maf = 0.5 * (self._last_maf + maf)
                    fuel_l_per_s = (avg_maf / STOICHIOMETRIC_AFR) / PETROL_DENSITY_G_PER_L
                    self._fuel_used_l += fuel_l_per_s * dt
                    self._fuel_integral_samples += 1
                elif (
                    fuel_cons is not None
                    and self._last_fuel_cons is not None
                    and speed is not None
                    and self._last_speed is not None
                    and speed >= 2.0
                ):
                    avg_v = 0.5 * (self._last_speed + speed)
                    delta_km = avg_v * (dt / 3600.0)
                    avg_fc = 0.5 * (self._last_fuel_cons + fuel_cons)
                    self._fuel_used_l += (avg_fc / 100.0) * delta_km
                    self._fuel_integral_samples += 1
            elif dt > self.max_gap_seconds:
                self._interrupted_seconds += dt

        self._last_ts = ts
        self._last_valid_frame_ts = ts
        self._last_speed = speed
        self._last_rpm = rpm
        self._last_maf = maf
        self._last_fuel_cons = fuel_cons

    def record_missing(self, ts: float, gap_seconds: float = 0.0) -> None:
        """Record a dropped/unavailable tick during an active session."""
        if not self._active:
            return
        self._missing_samples += 1
        if gap_seconds > 0.0:
            self._last_ts = ts

    def compute_connection_state(self, running: bool, now: float) -> Tuple[ConnectionState, Optional[float]]:
        """Derive connection state and freshness age from provider run state and timestamps."""
        if not running:
            freshness = None if self._last_valid_frame_ts is None else max(0.0, now - self._last_valid_frame_ts)
            return ConnectionState.STOPPED, freshness
        if self._last_valid_frame_ts is None:
            return ConnectionState.DISCONNECTED, None
        age = max(0.0, now - self._last_valid_frame_ts)
        if age <= self.stale_after_seconds:
            return ConnectionState.CONNECTED, round(age, 1)
        if age <= self.stale_after_seconds * 2.0:
            return ConnectionState.STALE, round(age, 1)
        return ConnectionState.DISCONNECTED, round(age, 1)

    def snapshot(self, now: Optional[float] = None, vehicle_label: str = "No vehicle connected") -> SessionStats:
        if not self._active or self._started_ts is None:
            return SessionStats(
                active=False,
                vehicle_label=vehicle_label,
                rpm_bands=[
                    RpmBandStats(label=label, min_rpm=lo, max_rpm=hi, seconds=0.0, percentage=0.0)
                    for label, lo, hi in RPM_BAND_DEFS
                ],
            )

        ref = self._last_ts if now is None else max(self._started_ts, float(now))
        duration = max(0.0, ref - self._started_ts)

        total_band_s = sum(self._band_seconds)
        rpm_bands = [
            RpmBandStats(
                label=label,
                min_rpm=lo,
                max_rpm=hi,
                seconds=round(self._band_seconds[i], 1),
                percentage=round((self._band_seconds[i] / total_band_s) * 100.0, 1) if total_band_s > 0 else 0.0,
            )
            for i, (label, lo, hi) in enumerate(RPM_BAND_DEFS)
        ]

        estimated_distance = round(self._distance_km, 3) if self._distance_samples > 0 else None
        avg_speed = round(self._speed_sum / self._speed_count, 1) if self._speed_count > 0 else None
        avg_rpm = round(self._rpm_sum / self._rpm_count, 0) if self._rpm_count > 0 else None

        if self._fuel_integral_samples >= 2:
            fuel_used = round(self._fuel_used_l, 3)
            fuel_note = "Estimated from airflow (MAF) / consumption samples during connected intervals."
        else:
            fuel_used = None
            fuel_note = "Insufficient airflow or fuel-consumption data to estimate fuel used."

        return SessionStats(
            active=True,
            started_at=self._started_iso,
            vehicle_label=vehicle_label,
            session_duration_s=round(duration, 1),
            valid_samples=self._valid_samples,
            missing_samples=self._missing_samples,
            interrupted_seconds=round(self._interrupted_seconds, 1),
            estimated_distance_km=estimated_distance,
            avg_speed_kmh=avg_speed,
            max_speed_kmh=round(self._max_speed, 1) if self._max_speed is not None else None,
            avg_rpm=avg_rpm,
            max_rpm=round(self._max_rpm, 0) if self._max_rpm is not None else None,
            idle_duration_s=round(self._idle_duration_s, 1),
            rpm_bands=rpm_bands,
            estimated_fuel_used_l=fuel_used,
            fuel_estimate_note=fuel_note,
        )
