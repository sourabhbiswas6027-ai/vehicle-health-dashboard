"""Multi-brand vehicle telemetry simulator with explicit capability profiles.

Provides realistic simulated vehicles from multiple manufacturers, including
turbocharged, naturally aspirated, and unknown-identity vehicles. All vehicle
identification and readings are clearly labeled as simulated.
"""

from __future__ import annotations

import math
import random
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple

from backend.models import (
    ConnectionState,
    DiagnosticCode,
    IdentitySource,
    ScenarioId,
    ScenarioInfo,
    SENSOR_KEYS,
    SensorQuality,
    SensorReading,
    Severity,
    SimulatedVehicleInfo,
    SourceType,
    TelemetryFrame,
    VehicleField,
    VehicleProfile,
)
from backend.providers.base import SENSOR_METADATA, VehicleDataProvider


@dataclass(frozen=True)
class _VehicleSpec:
    id: str
    name: str
    summary: str
    vin: Optional[str]
    manufacturer: Optional[str]
    model: Optional[str]
    year: Optional[str]
    engine: Optional[str]
    variant: Optional[str]
    is_turbo: bool
    redline_rpm: float
    idle_rpm: float
    normal_coolant_c: float
    cruise_rpm_at_90: float
    tank_capacity_l: float
    supported_sensors: Tuple[str, ...]
    capability_note: str


SIMULATED_VEHICLES: List[_VehicleSpec] = [
    _VehicleSpec(
        id="sim_toyota_corolla",
        name="Toyota Corolla Altis (Simulated)",
        summary="Naturally aspirated 1.8L petrol sedan. No turbo boost sensor reported.",
        vin="SIM000TOY00202201",
        manufacturer="Toyota",
        model="Corolla Altis",
        year="2022",
        engine="1.8L Naturally Aspirated Petrol",
        variant="VL CVT",
        is_turbo=False,
        redline_rpm=6400.0,
        idle_rpm=740.0,
        normal_coolant_c=89.5,
        cruise_rpm_at_90=1950.0,
        tank_capacity_l=50.0,
        supported_sensors=(
            "speed_kmh",
            "rpm",
            "coolant_temp_c",
            "intake_air_temp_c",
            "engine_load_pct",
            "throttle_pct",
            "battery_voltage_v",
            "fuel_level_pct",
            "fuel_consumption_l_per_100km",
            "airflow_g_s",
        ),
        capability_note="Simulated naturally aspirated vehicle: turbo boost is not supported.",
    ),
    _VehicleSpec(
        id="sim_vw_virtus",
        name="Volkswagen Virtus (Simulated)",
        summary="Turbocharged 1.0L TSI petrol sedan supporting all 11 telemetry channels.",
        vin="SIM000VWG00202302",
        manufacturer="Volkswagen",
        model="Virtus",
        year="2023",
        engine="1.0L TSI Turbo Petrol",
        variant="Topline AT",
        is_turbo=True,
        redline_rpm=6500.0,
        idle_rpm=810.0,
        normal_coolant_c=91.5,
        cruise_rpm_at_90=2250.0,
        tank_capacity_l=45.0,
        supported_sensors=tuple(SENSOR_KEYS),
        capability_note="Simulated turbocharged vehicle: all 11 telemetry channels supported.",
    ),
    _VehicleSpec(
        id="sim_honda_city",
        name="Honda City (Simulated)",
        summary="Naturally aspirated 1.5L petrol sedan with higher-revving profile; no turbo boost.",
        vin="SIM000HON00202103",
        manufacturer="Honda",
        model="City",
        year="2021",
        engine="1.5L i-VTEC Petrol",
        variant="ZX MT",
        is_turbo=False,
        redline_rpm=6600.0,
        idle_rpm=760.0,
        normal_coolant_c=88.5,
        cruise_rpm_at_90=2400.0,
        tank_capacity_l=40.0,
        supported_sensors=(
            "speed_kmh",
            "rpm",
            "coolant_temp_c",
            "intake_air_temp_c",
            "engine_load_pct",
            "throttle_pct",
            "battery_voltage_v",
            "fuel_level_pct",
            "fuel_consumption_l_per_100km",
            "airflow_g_s",
        ),
        capability_note="Simulated naturally aspirated vehicle: turbo boost is not supported.",
    ),
    _VehicleSpec(
        id="sim_unknown_vehicle",
        name="Unknown Vehicle (Simulated)",
        summary="Incomplete provider identity (no VIN/make/model) and basic core sensors only.",
        vin=None,
        manufacturer=None,
        model=None,
        year=None,
        engine=None,
        variant=None,
        is_turbo=False,
        redline_rpm=6500.0,
        idle_rpm=800.0,
        normal_coolant_c=90.0,
        cruise_rpm_at_90=2200.0,
        tank_capacity_l=45.0,
        supported_sensors=(
            "speed_kmh",
            "rpm",
            "coolant_temp_c",
            "engine_load_pct",
            "throttle_pct",
            "battery_voltage_v",
            "fuel_level_pct",
        ),
        capability_note="Basic provider capability: intake air, MAF airflow, turbo boost, and fuel consumption estimate are not reported.",
    ),
]

VEHICLE_MAP: Dict[str, _VehicleSpec] = {v.id: v for v in SIMULATED_VEHICLES}


SCENARIOS: List[ScenarioInfo] = [
    ScenarioInfo(
        id=ScenarioId.ENGINE_OFF.value,
        name="Engine Off",
        description="Ignition on, engine stopped. Battery resting voltage and ambient-warm sensors.",
        category="stationary",
    ),
    ScenarioInfo(
        id=ScenarioId.IDLE.value,
        name="Idle",
        description="Warm engine idling smoothly while stationary.",
        category="stationary",
    ),
    ScenarioInfo(
        id=ScenarioId.CITY_DRIVING.value,
        name="City Driving",
        description="Stop-and-go urban driving between 0 and 58 km/h with moderate load.",
        category="driving",
    ),
    ScenarioInfo(
        id=ScenarioId.HIGHWAY_DRIVING.value,
        name="Highway Driving",
        description="Steady cruising between 84 and 102 km/h with efficient fuel consumption.",
        category="driving",
    ),
    ScenarioInfo(
        id=ScenarioId.ACCELERATION.value,
        name="Acceleration",
        description="Repeated brisk pulls with rising RPM, high throttle, and turbo boost (if supported).",
        category="driving",
    ),
    ScenarioInfo(
        id=ScenarioId.COOLING_AFTER_DRIVING.value,
        name="Cooling After Driving",
        description="Engine stopped after a drive; coolant and intake temperatures gradually decline.",
        category="stationary",
    ),
    ScenarioInfo(
        id=ScenarioId.MISSING_SENSORS.value,
        name="Missing Sensor Readings",
        description="Simulates temporarily missing optional PIDs even if normally supported.",
        category="fault_test",
    ),
    ScenarioInfo(
        id=ScenarioId.DIAGNOSTIC_FAULT.value,
        name="Reported Diagnostic Fault",
        description="Simulated driving with synthetic DTCs and sustained elevated coolant temperature.",
        category="fault_test",
    ),
    ScenarioInfo(
        id=ScenarioId.CONNECTION_INTERRUPTION.value,
        name="Connection Interruption",
        description="Alternates between live simulated frames and dropped packets to test stale/offline handling.",
        category="fault_test",
    ),
]

SCENARIO_MAP: Dict[str, ScenarioInfo] = {s.id: s for s in SCENARIOS}


def _make_field(key: str, label: str, value: Optional[str], fallback: str, simulated: bool) -> VehicleField:
    if value is None or not str(value).strip():
        return VehicleField(
            key=key,
            label=label,
            value=None,
            source=IdentitySource.UNAVAILABLE,
            reliable=False,
            fallback_text=fallback,
            note="Not reported by simulated provider.",
        )
    return VehicleField(
        key=key,
        label=label,
        value=str(value).strip(),
        source=IdentitySource.SIMULATED if simulated else IdentitySource.PROVIDER_REPORTED,
        reliable=True,
        fallback_text=fallback,
        note="Synthetic simulated vehicle data." if simulated else "Reported by vehicle provider.",
    )


def _make_sensor(
    key: str,
    value: Optional[float],
    *,
    available: bool = True,
    quality: SensorQuality = SensorQuality.GOOD,
    reason: Optional[str] = None,
    supported: bool = True,
    precision: int = 1,
) -> SensorReading:
    meta = SENSOR_METADATA[key]
    if not supported:
        return SensorReading(
            key=key,
            label=meta["label"],
            unit=meta["unit"],
            value=None,
            available=False,
            quality=SensorQuality.UNAVAILABLE,
            reason=reason or "Not supported by the current vehicle data provider.",
            supported=False,
        )
    if not available or value is None:
        return SensorReading(
            key=key,
            label=meta["label"],
            unit=meta["unit"],
            value=None,
            available=False,
            quality=SensorQuality.UNAVAILABLE,
            reason=reason or "Not available from provider",
            supported=True,
        )
    return SensorReading(
        key=key,
        label=meta["label"],
        unit=meta["unit"],
        value=round(float(value), precision),
        available=True,
        quality=quality,
        reason=reason,
        supported=True,
    )


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


class SimulatorProvider(VehicleDataProvider):
    """Multi-brand in-memory telemetry simulator honoring per-vehicle sensor capabilities."""

    provider_id = "simulator"
    provider_name = "Multi-Vehicle Telemetry Simulator"
    source_type = SourceType.SIMULATED

    def __init__(
        self,
        initial_vehicle: str = "sim_toyota_corolla",
        initial_scenario: str = ScenarioId.CITY_DRIVING.value,
        seed: Optional[int] = None,
    ) -> None:
        if initial_vehicle not in VEHICLE_MAP:
            raise ValueError(f"Unknown simulated vehicle: {initial_vehicle}")
        if initial_scenario not in SCENARIO_MAP:
            raise ValueError(f"Unknown scenario: {initial_scenario}")
        self._vehicle_id = initial_vehicle
        self._scenario = initial_scenario
        self._running = False
        self._connection_state = ConnectionState.STOPPED
        self._elapsed_s = 0.0
        self._last_read_ts: Optional[float] = None
        self._fuel_level_pct = 68.5
        self._coolant_temp = VEHICLE_MAP[initial_vehicle].normal_coolant_c
        self._intake_temp = 38.0
        self._rng = random.Random(seed)

    @property
    def _spec(self) -> _VehicleSpec:
        return VEHICLE_MAP[self._vehicle_id]

    def connect(self) -> None:
        self._running = True
        self._connection_state = ConnectionState.CONNECTED
        self._last_read_ts = None

    def disconnect(self) -> None:
        self._running = False
        self._connection_state = ConnectionState.STOPPED
        self._last_read_ts = None

    def is_running(self) -> bool:
        return self._running

    def connection_state(self) -> ConnectionState:
        return self._connection_state

    def list_vehicles(self) -> List[SimulatedVehicleInfo]:
        return [
            SimulatedVehicleInfo(
                id=v.id,
                name=v.name,
                summary=v.summary,
                manufacturer=v.manufacturer,
                model=v.model,
                year=v.year,
                engine=v.engine,
                variant=v.variant,
                has_vin=bool(v.vin),
                identity_complete=all([v.vin, v.manufacturer, v.model, v.year, v.engine, v.variant]),
                is_turbo=v.is_turbo,
                redline_rpm=v.redline_rpm,
                supported_sensors=list(v.supported_sensors),
                supported_sensor_count=len(v.supported_sensors),
            )
            for v in SIMULATED_VEHICLES
        ]

    def get_vehicle_id(self) -> Optional[str]:
        return self._vehicle_id

    def set_vehicle(self, vehicle_id: str) -> None:
        if vehicle_id not in VEHICLE_MAP:
            raise ValueError(f"Unknown simulated vehicle '{vehicle_id}'. Valid options: {list(VEHICLE_MAP)}")
        self._vehicle_id = vehicle_id
        self.reset()

    def get_vehicle_profile(self) -> VehicleProfile:
        v = self._spec
        connected = self._running
        if not connected:
            return VehicleProfile(
                profile_id="none",
                connected=False,
                display_name="No vehicle connected",
                source_type=None,
                is_simulated=False,
                identity_complete=False,
                supported_sensors=[],
                redline_rpm=6500.0,
                capability_note="No vehicle data provider connected.",
            )

        complete = all([v.vin, v.manufacturer, v.model, v.year, v.engine, v.variant])
        if v.manufacturer and v.model:
            display = f"{v.year + ' ' if v.year else ''}{v.manufacturer} {v.model}".strip()
        elif v.manufacturer:
            display = v.manufacturer
        else:
            display = "Unknown Vehicle"

        return VehicleProfile(
            profile_id=v.id,
            connected=True,
            display_name=display,
            source_type=SourceType.SIMULATED,
            is_simulated=True,
            identity_complete=complete,
            vin=_make_field("vin", "VIN", v.vin, "Not available", True),
            manufacturer=_make_field("manufacturer", "Manufacturer", v.manufacturer, "Unknown", True),
            model=_make_field("model", "Model", v.model, "Unknown", True),
            year=_make_field("year", "Year", v.year, "Unknown", True),
            engine=_make_field("engine", "Engine", v.engine, "Unknown", True),
            variant=_make_field("variant", "Variant", v.variant, "Unknown", True),
            supported_sensors=list(v.supported_sensors),
            redline_rpm=v.redline_rpm,
            capability_note=v.capability_note,
        )

    def list_scenarios(self) -> List[ScenarioInfo]:
        return list(SCENARIOS)

    def get_scenario(self) -> Optional[str]:
        return self._scenario

    def set_scenario(self, scenario_id: str) -> None:
        if scenario_id not in SCENARIO_MAP:
            raise ValueError(f"Unknown scenario '{scenario_id}'. Valid options: {list(SCENARIO_MAP)}")
        self._scenario = scenario_id
        self._elapsed_s = 0.0
        if scenario_id == ScenarioId.COOLING_AFTER_DRIVING.value:
            self._coolant_temp = self._spec.normal_coolant_c + 8.0
            self._intake_temp = 49.0
        elif scenario_id == ScenarioId.ENGINE_OFF.value:
            self._coolant_temp = 36.0
            self._intake_temp = 31.0
        elif scenario_id == ScenarioId.DIAGNOSTIC_FAULT.value:
            self._coolant_temp = 102.2
            self._intake_temp = 45.0
        elif scenario_id == ScenarioId.ACCELERATION.value:
            self._coolant_temp = self._spec.normal_coolant_c + 2.0
            self._intake_temp = 42.0
        else:
            self._coolant_temp = self._spec.normal_coolant_c
            self._intake_temp = 38.5
        if self._running:
            self._connection_state = ConnectionState.CONNECTED

    def reset(self) -> None:
        self._elapsed_s = 0.0
        self._last_read_ts = None
        self._fuel_level_pct = 68.5
        self._coolant_temp = self._spec.normal_coolant_c
        self._intake_temp = 38.5
        if self._running:
            self._connection_state = ConnectionState.CONNECTED

    def _noise(self, amplitude: float) -> float:
        return self._rng.uniform(-amplitude, amplitude)

    def _estimate_consumption_from_maf(self, airflow_g_s: float, speed_kmh: float) -> Optional[float]:
        """Stoichiometric petrol estimate from MAF (g/s). Returns L/100 km only when moving."""
        if speed_kmh < 2.0 or airflow_g_s <= 0.1:
            return None
        fuel_l_per_h = (airflow_g_s / 14.7) * 3600.0 / 745.0
        return _clamp((fuel_l_per_h / speed_kmh) * 100.0, 2.0, 35.0)

    def read_frame(self, now: Optional[float] = None) -> Optional[TelemetryFrame]:
        if not self._running:
            return None

        spec = self._spec
        supported = set(spec.supported_sensors)
        ts = time.time() if now is None else float(now)
        dt = 1.0 if self._last_read_ts is None else max(0.0, min(5.0, ts - self._last_read_ts))
        self._last_read_ts = ts
        self._elapsed_s += dt
        t = self._elapsed_s

        if self._scenario == ScenarioId.CONNECTION_INTERRUPTION.value:
            phase = t % 15.0
            if 8.0 <= phase < 15.0:
                self._connection_state = ConnectionState.DISCONNECTED
                return None
            self._connection_state = ConnectionState.CONNECTED

        self._connection_state = ConnectionState.CONNECTED
        scenario = self._scenario
        dtcs: List[DiagnosticCode] = []
        notes: List[str] = ["Simulated data for evaluation — not connected to a real vehicle."]

        speed = 0.0
        rpm = 0.0
        load = 0.0
        throttle = 0.0
        battery = 12.5
        boost: Optional[float] = 0.0 if spec.is_turbo else None
        airflow: Optional[float] = 0.0
        fuel_cons: Optional[float] = None
        fuel_cons_reason: Optional[str] = None
        temp_overrides: Dict[str, SensorReading] = {}

        if scenario == ScenarioId.ENGINE_OFF.value:
            self._coolant_temp = max(29.0, self._coolant_temp - 0.03 * dt)
            self._intake_temp = max(28.0, self._intake_temp - 0.02 * dt)
            battery = 12.42 + self._noise(0.04)
            fuel_cons = None
            fuel_cons_reason = "Engine is off — fuel consumption unavailable."
            notes.append("Engine is off with ignition on (accessory/ON state simulated).")

        elif scenario == ScenarioId.IDLE.value:
            rpm = spec.idle_rpm + 18.0 * math.sin(t * 0.7) + self._noise(12.0)
            speed = 0.0
            self._coolant_temp += (spec.normal_coolant_c - self._coolant_temp) * min(1.0, 0.08 * dt) + self._noise(0.12)
            self._intake_temp += (40.5 - self._intake_temp) * min(1.0, 0.05 * dt) + self._noise(0.15)
            load = 20.5 + 1.8 * math.sin(t * 0.4) + self._noise(0.8)
            throttle = 11.8 + self._noise(0.4)
            battery = 14.12 + self._noise(0.05)
            boost = -0.60 + self._noise(0.02) if spec.is_turbo else None
            airflow = 2.95 + 0.18 * math.sin(t * 0.5) + self._noise(0.08)
            fuel_cons = None
            fuel_cons_reason = "Speed is 0 km/h — L/100 km is undefined while stationary."

        elif scenario == ScenarioId.CITY_DRIVING.value:
            cycle = t % 45.0
            if cycle < 6.0:
                speed = 0.0
            elif cycle < 18.0:
                p = (cycle - 6.0) / 12.0
                speed = 46.0 * (0.5 - 0.5 * math.cos(math.pi * p))
            elif cycle < 29.0:
                speed = 46.0 + 7.0 * math.sin((cycle - 18.0) * 0.7)
            elif cycle < 38.0:
                p = (cycle - 29.0) / 9.0
                speed = 48.0 * (0.5 + 0.5 * math.cos(math.pi * p))
            else:
                speed = 0.0
            speed = max(0.0, speed + self._noise(0.9 if speed > 1 else 0.0))

            if speed < 1.0:
                rpm = spec.idle_rpm + self._noise(16.0)
                load = 22.0 + self._noise(1.2)
                throttle = 12.0 + self._noise(0.6)
                boost = -0.56 + self._noise(0.03) if spec.is_turbo else None
                airflow = 3.1 + self._noise(0.15)
                fuel_cons = None
                fuel_cons_reason = "Stationary at traffic stop — L/100 km undefined."
            else:
                accel_factor = 1.0 if 6.0 <= cycle < 18.0 else (-0.4 if 29.0 <= cycle < 38.0 else 0.15)
                gear_wave = 1.0 + 0.12 * math.sin(speed * 0.25)
                rpm = _clamp(
                    spec.idle_rpm + 350.0 + speed * (spec.cruise_rpm_at_90 / 70.0) * gear_wave + max(0.0, accel_factor) * 420.0 + self._noise(45.0),
                    spec.idle_rpm,
                    spec.redline_rpm * 0.72,
                )
                throttle = _clamp(18.0 + speed * 0.42 + accel_factor * 24.0 + self._noise(2.0), 10.0, 72.0)
                load = _clamp(28.0 + speed * 0.5 + accel_factor * 28.0 + self._noise(2.5), 16.0, 86.0)
                boost = _clamp(-0.35 + (load / 100.0) * 0.95 + self._noise(0.04), -0.65, 0.72) if spec.is_turbo else None
                airflow = _clamp(3.2 + (rpm / 1000.0) * (load / 100.0) * 14.5 + self._noise(0.5), 2.5, 42.0)
                fuel_cons = self._estimate_consumption_from_maf(airflow, speed)

            self._coolant_temp += (spec.normal_coolant_c + 1.2 - self._coolant_temp) * min(1.0, 0.06 * dt) + self._noise(0.15)
            self._intake_temp += (40.0 - self._intake_temp) * min(1.0, 0.04 * dt) + self._noise(0.18)
            battery = 14.18 + self._noise(0.06)

        elif scenario == ScenarioId.HIGHWAY_DRIVING.value:
            speed = 92.0 + 7.5 * math.sin(t * 0.18) + self._noise(0.8)
            rpm = spec.cruise_rpm_at_90 + (speed - 92.0) * 24.0 + self._noise(25.0)
            throttle = _clamp(29.0 + 5.0 * math.sin(t * 0.18) + self._noise(1.2), 18.0, 48.0)
            load = _clamp(40.0 + 7.0 * math.sin(t * 0.18) + self._noise(1.8), 26.0, 62.0)
            boost = _clamp(0.18 + 0.14 * math.sin(t * 0.18) + self._noise(0.03), -0.1, 0.48) if spec.is_turbo else None
            airflow = _clamp(19.0 + 3.0 * math.sin(t * 0.18) + self._noise(0.5), 14.0, 29.0)
            self._coolant_temp += (spec.normal_coolant_c + 1.0 - self._coolant_temp) * min(1.0, 0.06 * dt) + self._noise(0.12)
            self._intake_temp += (36.5 - self._intake_temp) * min(1.0, 0.05 * dt) + self._noise(0.15)
            battery = 14.24 + self._noise(0.04)
            fuel_cons = self._estimate_consumption_from_maf(airflow, speed)

        elif scenario == ScenarioId.ACCELERATION.value:
            cycle = t % 22.0
            if cycle < 11.0:
                p = cycle / 11.0
                speed = 26.0 + 88.0 * (p ** 1.05) + self._noise(1.0)
                rpm = _clamp(
                    1900.0 + (spec.redline_rpm - 2900.0) * ((cycle % 4.0) / 4.0) + p * 550.0 + self._noise(60.0),
                    1800.0,
                    spec.redline_rpm - 450.0,
                )
                throttle = _clamp(68.0 + 24.0 * p + self._noise(2.0), 58.0, 96.0)
                load = _clamp(78.0 + 17.0 * p + self._noise(1.5), 68.0, 97.0)
                boost = _clamp(0.52 + 0.42 * p + self._noise(0.04), 0.3, 1.02) if spec.is_turbo else None
                airflow = _clamp(28.0 + 34.0 * p + self._noise(1.2), 22.0, 68.0)
            elif cycle < 16.0:
                speed = 108.0 - (cycle - 11.0) * 6.0 + self._noise(1.0)
                rpm = _clamp(2900.0 - (cycle - 11.0) * 180.0 + self._noise(40.0), 1900.0, 3200.0)
                throttle = 26.0 + self._noise(1.5)
                load = 34.0 + self._noise(2.0)
                boost = 0.05 + self._noise(0.03) if spec.is_turbo else None
                airflow = 16.0 + self._noise(0.7)
            else:
                p = (cycle - 16.0) / 6.0
                speed = max(26.0, 78.0 - 52.0 * p + self._noise(0.8))
                rpm = _clamp(1950.0 - 350.0 * p + self._noise(35.0), 1200.0, 2200.0)
                throttle = 14.0 + self._noise(1.0)
                load = 19.0 + self._noise(1.5)
                boost = -0.38 + self._noise(0.03) if spec.is_turbo else None
                airflow = 6.5 + self._noise(0.35)
            self._coolant_temp += (spec.normal_coolant_c + 4.5 - self._coolant_temp) * min(1.0, 0.05 * dt) + self._noise(0.18)
            self._intake_temp += (45.0 - self._intake_temp) * min(1.0, 0.04 * dt) + self._noise(0.2)
            battery = 14.22 + self._noise(0.05)
            fuel_cons = self._estimate_consumption_from_maf(airflow, speed)

        elif scenario == ScenarioId.COOLING_AFTER_DRIVING.value:
            speed = 0.0
            rpm = 0.0
            load = 0.0
            throttle = 0.0
            boost = 0.0 if spec.is_turbo else None
            airflow = 0.0
            self._coolant_temp = max(48.0, self._coolant_temp - 0.35 * dt + self._noise(0.06))
            self._intake_temp = max(31.0, self._intake_temp - 0.16 * dt + self._noise(0.08))
            battery = 12.64 + self._noise(0.03)
            fuel_cons = None
            fuel_cons_reason = "Engine is off during cool-down."

        elif scenario == ScenarioId.MISSING_SENSORS.value:
            speed = 54.0 + 8.0 * math.sin(t * 0.25) + self._noise(0.8)
            rpm = 1950.0 + 280.0 * math.sin(t * 0.25) + self._noise(30.0)
            load = 38.0 + 6.0 * math.sin(t * 0.25) + self._noise(1.5)
            throttle = 24.0 + 4.0 * math.sin(t * 0.25) + self._noise(1.0)
            self._coolant_temp += (spec.normal_coolant_c - self._coolant_temp) * min(1.0, 0.05 * dt) + self._noise(0.12)
            battery = 14.15 + self._noise(0.05)
            boost = None
            airflow = None
            fuel_cons = None
            for opt_key in ("intake_air_temp_c", "turbo_boost_bar", "airflow_g_s", "fuel_consumption_l_per_100km"):
                if opt_key in supported:
                    temp_overrides[opt_key] = _make_sensor(
                        opt_key,
                        None,
                        available=False,
                        supported=True,
                        reason="Temporarily missing PID response (no data received).",
                    )
            notes.append("Temporarily missing sensors are explicitly marked unavailable and never fabricated.")

        elif scenario == ScenarioId.DIAGNOSTIC_FAULT.value:
            speed = 64.0 + 10.0 * math.sin(t * 0.22) + self._noise(1.0)
            rpm = 2450.0 + 380.0 * math.sin(t * 0.22) + self._noise(35.0)
            throttle = 46.0 + 6.0 * math.sin(t * 0.22) + self._noise(1.5)
            load = 64.0 + 8.0 * math.sin(t * 0.22) + self._noise(2.0)
            boost = _clamp(0.08 + 0.06 * math.sin(t * 0.22) + self._noise(0.03), -0.1, 0.25) if spec.is_turbo else None
            airflow = _clamp(14.5 + 2.4 * math.sin(t * 0.22) + self._noise(0.5), 10.0, 22.0)
            self._coolant_temp = _clamp(103.2 + 1.1 * math.sin(t * 0.15) + self._noise(0.15), 101.0, 105.5)
            self._intake_temp = _clamp(47.0 + self._noise(0.25), 44.0, 50.0)
            battery = 13.72 + self._noise(0.05)
            fuel_cons = self._estimate_consumption_from_maf(airflow, speed)
            if spec.is_turbo:
                dtcs.append(
                    DiagnosticCode(
                        code="P0299",
                        severity=Severity.WARNING,
                        title="Turbocharger Underboost Condition (Simulated)",
                        description=(
                            "Measured boost pressure is below the engine control unit's expected target "
                            "for the current load and RPM."
                        ),
                        guidance=(
                            "Avoid hard acceleration and have intake piping, charge-air hoses, wastegate "
                            "control, and boost sensors inspected by a qualified technician."
                        ),
                    )
                )
            else:
                dtcs.append(
                    DiagnosticCode(
                        code="P0171",
                        severity=Severity.WARNING,
                        title="System Too Lean — Bank 1 (Simulated)",
                        description=(
                            "Fuel trim readings indicate more air or less fuel than expected for normal combustion."
                        ),
                        guidance=(
                            "Have intake vacuum leaks, airflow sensors, and fuel delivery checked by a "
                            "qualified technician before replacing any component."
                        ),
                    )
                )
            dtcs.append(
                DiagnosticCode(
                    code="P0128",
                    severity=Severity.INFO,
                    title="Coolant Thermostat Monitoring Note (Simulated Example)",
                    description=(
                        "Example informational fault code demonstrating plain-language descriptions "
                        "without confirming a failed part."
                    ),
                    guidance=(
                        "Review code history and freeze-frame data with a qualified technician."
                    ),
                )
            )
            notes.append("Simulated diagnostic fault scenario — codes are synthetic examples only.")

        elif scenario == ScenarioId.CONNECTION_INTERRUPTION.value:
            speed = 58.0 + 6.0 * math.sin(t * 0.35) + self._noise(0.7)
            rpm = 2050.0 + 180.0 * math.sin(t * 0.35) + self._noise(25.0)
            load = 36.0 + 5.0 * math.sin(t * 0.35) + self._noise(1.2)
            throttle = 25.0 + 3.0 * math.sin(t * 0.35) + self._noise(0.8)
            boost = 0.08 + 0.07 * math.sin(t * 0.35) + self._noise(0.02) if spec.is_turbo else None
            airflow = 13.5 + 1.8 * math.sin(t * 0.35) + self._noise(0.4)
            self._coolant_temp += (spec.normal_coolant_c + 0.8 - self._coolant_temp) * min(1.0, 0.05 * dt) + self._noise(0.1)
            self._intake_temp += (39.0 - self._intake_temp) * min(1.0, 0.04 * dt) + self._noise(0.15)
            battery = 14.16 + self._noise(0.04)
            fuel_cons = self._estimate_consumption_from_maf(airflow, speed)
            notes.append("Periodic simulated dropouts occur every ~15 seconds to verify stale/offline handling.")

        # Simulated fuel depletion when engine runs
        if "airflow_g_s" in supported and airflow is not None and airflow > 0.1 and rpm > 400:
            fuel_l_per_s = (airflow / 14.7) / 745.0
            self._fuel_level_pct = max(5.0, self._fuel_level_pct - (fuel_l_per_s / spec.tank_capacity_l) * 100.0 * dt)

        candidate_sensors: Dict[str, SensorReading] = {
            "speed_kmh": _make_sensor("speed_kmh", speed, supported=("speed_kmh" in supported), precision=1),
            "rpm": _make_sensor("rpm", rpm, supported=("rpm" in supported), precision=0),
            "coolant_temp_c": _make_sensor("coolant_temp_c", self._coolant_temp, supported=("coolant_temp_c" in supported), precision=1),
            "intake_air_temp_c": _make_sensor("intake_air_temp_c", self._intake_temp, supported=("intake_air_temp_c" in supported), precision=1),
            "engine_load_pct": _make_sensor("engine_load_pct", load, supported=("engine_load_pct" in supported), precision=1),
            "throttle_pct": _make_sensor("throttle_pct", throttle, supported=("throttle_pct" in supported), precision=1),
            "battery_voltage_v": _make_sensor("battery_voltage_v", battery, supported=("battery_voltage_v" in supported), precision=2),
            "fuel_level_pct": _make_sensor("fuel_level_pct", self._fuel_level_pct, supported=("fuel_level_pct" in supported), precision=1),
            "fuel_consumption_l_per_100km": _make_sensor(
                "fuel_consumption_l_per_100km",
                fuel_cons,
                available=(fuel_cons is not None) and ("fuel_consumption_l_per_100km" in supported),
                supported=("fuel_consumption_l_per_100km" in supported),
                quality=SensorQuality.ESTIMATED if fuel_cons is not None else SensorQuality.UNAVAILABLE,
                reason=(
                    "Not supported by the current vehicle data provider."
                    if "fuel_consumption_l_per_100km" not in supported
                    else (fuel_cons_reason if fuel_cons is None else "Estimated from MAF airflow and vehicle speed.")
                ),
                precision=1,
            ),
            "turbo_boost_bar": _make_sensor(
                "turbo_boost_bar",
                boost,
                available=(boost is not None) and ("turbo_boost_bar" in supported),
                supported=("turbo_boost_bar" in supported),
                precision=2,
            ),
            "airflow_g_s": _make_sensor(
                "airflow_g_s",
                airflow,
                available=(airflow is not None) and ("airflow_g_s" in supported),
                supported=("airflow_g_s" in supported),
                precision=2,
            ),
        }
        candidate_sensors.update(temp_overrides)

        iso = datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()
        return TelemetryFrame(
            timestamp=ts,
            iso_timestamp=iso,
            vehicle_id=spec.id,
            source_type=SourceType.SIMULATED,
            source_label="Multi-Vehicle Telemetry Simulator",
            scenario=scenario,
            connection_state=ConnectionState.CONNECTED,
            data_freshness_s=0.0,
            sensors=candidate_sensors,
            dtcs=dtcs,
            notes=notes,
        )
