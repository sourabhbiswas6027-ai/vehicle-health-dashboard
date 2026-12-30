"""Vehicle data provider interface separated from presentation and analytics."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Dict, List, Optional

from backend.models import (
    ConnectionState,
    ScenarioInfo,
    SimulatedVehicleInfo,
    SourceType,
    TelemetryFrame,
    VehicleProfile,
)


SENSOR_METADATA: Dict[str, Dict[str, str]] = {
    "speed_kmh": {"label": "Vehicle Speed", "unit": "km/h"},
    "rpm": {"label": "Engine RPM", "unit": "RPM"},
    "coolant_temp_c": {"label": "Coolant Temp", "unit": "°C"},
    "intake_air_temp_c": {"label": "Intake Air Temp", "unit": "°C"},
    "engine_load_pct": {"label": "Engine Load", "unit": "%"},
    "throttle_pct": {"label": "Throttle Position", "unit": "%"},
    "battery_voltage_v": {"label": "Battery Voltage", "unit": "V"},
    "fuel_level_pct": {"label": "Fuel Level", "unit": "%"},
    "fuel_consumption_l_per_100km": {
        "label": "Fuel Consumption",
        "unit": "L/100 km",
    },
    "turbo_boost_bar": {"label": "Turbo Boost", "unit": "bar"},
    "airflow_g_s": {"label": "Airflow (MAF)", "unit": "g/s"},
}


class VehicleDataProvider(ABC):
    """Read-only abstract contract for multi-brand vehicle telemetry providers.

    Concrete implementations may supply simulated readings, in-memory imported
    sample files, or future authorized live vehicle data.

    By design, this interface contains NO methods to clear fault codes,
    modify vehicle configuration, or actuate vehicle components.
    """

    provider_id: str
    provider_name: str
    source_type: SourceType

    @abstractmethod
    def connect(self) -> None:
        """Start or attach to the read-only telemetry source."""

    @abstractmethod
    def disconnect(self) -> None:
        """Stop or detach from the telemetry source."""

    @abstractmethod
    def is_running(self) -> bool:
        """Return True when the provider is actively running."""

    @abstractmethod
    def connection_state(self) -> ConnectionState:
        """Return the current link state."""

    @abstractmethod
    def read_frame(self, now: Optional[float] = None) -> Optional[TelemetryFrame]:
        """Return the latest read-only TelemetryFrame, or None if no frame is available."""

    @abstractmethod
    def get_vehicle_profile(self) -> VehicleProfile:
        """Return the identity and capabilities reported by this provider (never guessing)."""

    def supported_sensors(self) -> List[str]:
        """Return sensor keys reported as supported by the current vehicle/provider."""
        return list(self.get_vehicle_profile().supported_sensors)

    def list_vehicles(self) -> List[SimulatedVehicleInfo]:
        """Optional list of selectable simulated vehicle profiles."""
        return []

    def get_vehicle_id(self) -> Optional[str]:
        return None

    def set_vehicle(self, vehicle_id: str) -> None:
        raise NotImplementedError("This provider does not support selecting vehicle profiles.")

    def list_scenarios(self) -> List[ScenarioInfo]:
        """Optional list of selectable scenarios (primarily for simulation)."""
        return []

    def get_scenario(self) -> Optional[str]:
        return None

    def set_scenario(self, scenario_id: str) -> None:
        raise NotImplementedError("This provider does not support simulation scenarios.")

    def reset(self) -> None:
        """Reset provider internal state (e.g., simulation timers)."""
        return None
