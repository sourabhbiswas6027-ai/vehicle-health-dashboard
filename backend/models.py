"""Pydantic models for multi-vehicle telemetry, identification, health, sessions, and insights.

No persistent storage models are defined; all structures are designed for bounded
in-memory operation only.
"""

from __future__ import annotations

from enum import Enum
from typing import Dict, List, Optional

from pydantic import BaseModel, Field


class SourceType(str, Enum):
    SIMULATED = "simulated"
    IMPORTED = "imported"
    LIVE = "live"


class ConnectionState(str, Enum):
    STOPPED = "stopped"
    CONNECTED = "connected"
    STALE = "stale"
    DISCONNECTED = "disconnected"


class SensorQuality(str, Enum):
    GOOD = "good"
    ESTIMATED = "estimated"
    UNAVAILABLE = "unavailable"
    STALE = "stale"


class Severity(str, Enum):
    NORMAL = "normal"
    INFO = "info"
    ATTENTION = "attention"
    WARNING = "warning"


class IdentitySource(str, Enum):
    PROVIDER_REPORTED = "provider_reported"
    SIMULATED = "simulated"
    USER_PROVIDED = "user_provided"
    UNAVAILABLE = "unavailable"


class ScenarioId(str, Enum):
    ENGINE_OFF = "engine_off"
    IDLE = "idle"
    CITY_DRIVING = "city_driving"
    HIGHWAY_DRIVING = "highway_driving"
    ACCELERATION = "acceleration"
    COOLING_AFTER_DRIVING = "cooling_after_driving"
    MISSING_SENSORS = "missing_sensors"
    DIAGNOSTIC_FAULT = "diagnostic_fault"
    CONNECTION_INTERRUPTION = "connection_interruption"


SENSOR_KEYS: List[str] = [
    "speed_kmh",
    "rpm",
    "coolant_temp_c",
    "intake_air_temp_c",
    "engine_load_pct",
    "throttle_pct",
    "battery_voltage_v",
    "fuel_level_pct",
    "fuel_consumption_l_per_100km",
    "turbo_boost_bar",
    "airflow_g_s",
]


class VehicleField(BaseModel):
    """Single vehicle identification field with explicit provenance."""

    key: str
    label: str
    value: Optional[str] = None
    source: IdentitySource = IdentitySource.UNAVAILABLE
    reliable: bool = False
    fallback_text: str = "Unknown"
    note: Optional[str] = None


class VehicleProfile(BaseModel):
    """Multi-brand vehicle profile built from provider data and optional user-provided details."""

    profile_id: str = "none"
    connected: bool = False
    display_name: str = "No vehicle connected"
    source_type: Optional[SourceType] = None
    is_simulated: bool = False
    identity_complete: bool = False
    has_user_provided_fields: bool = False
    vin: VehicleField = Field(
        default_factory=lambda: VehicleField(key="vin", label="VIN", fallback_text="Not available")
    )
    manufacturer: VehicleField = Field(
        default_factory=lambda: VehicleField(key="manufacturer", label="Manufacturer", fallback_text="Unknown")
    )
    model: VehicleField = Field(
        default_factory=lambda: VehicleField(key="model", label="Model", fallback_text="Unknown")
    )
    year: VehicleField = Field(
        default_factory=lambda: VehicleField(key="year", label="Year", fallback_text="Unknown")
    )
    engine: VehicleField = Field(
        default_factory=lambda: VehicleField(key="engine", label="Engine", fallback_text="Unknown")
    )
    variant: VehicleField = Field(
        default_factory=lambda: VehicleField(key="variant", label="Variant", fallback_text="Unknown")
    )
    supported_sensors: List[str] = Field(default_factory=list)
    redline_rpm: float = 6500.0
    capability_note: str = "No vehicle data provider connected."
    user_notes: Optional[str] = None


class ManualVehicleDetails(BaseModel):
    """Optional user-provided vehicle details stored strictly in memory."""

    vin: Optional[str] = Field(default=None, max_length=32)
    manufacturer: Optional[str] = Field(default=None, max_length=64)
    model: Optional[str] = Field(default=None, max_length=64)
    year: Optional[str] = Field(default=None, max_length=12)
    engine: Optional[str] = Field(default=None, max_length=80)
    variant: Optional[str] = Field(default=None, max_length=64)
    notes: Optional[str] = Field(default=None, max_length=240)


class SimulatedVehicleInfo(BaseModel):
    """Metadata describing an available simulated vehicle profile."""

    id: str
    name: str
    summary: str
    manufacturer: Optional[str] = None
    model: Optional[str] = None
    year: Optional[str] = None
    engine: Optional[str] = None
    variant: Optional[str] = None
    has_vin: bool = False
    identity_complete: bool = False
    is_turbo: bool = False
    redline_rpm: float = 6500.0
    supported_sensors: List[str] = Field(default_factory=list)
    supported_sensor_count: int = 0


class SensorReading(BaseModel):
    """A single sensor reading with explicit availability, support, and quality metadata."""

    key: str
    label: str
    unit: str
    value: Optional[float] = None
    available: bool = False
    quality: SensorQuality = SensorQuality.UNAVAILABLE
    reason: Optional[str] = None
    supported: bool = True


class DiagnosticCode(BaseModel):
    """Read-only diagnostic trouble code reported by a vehicle data provider."""

    code: str
    severity: Severity = Severity.ATTENTION
    title: str
    description: str
    guidance: str
    source_note: str = "Plain-language reference summary; verify with a qualified technician."


class TelemetryFrame(BaseModel):
    """Single timestamped snapshot produced by a VehicleDataProvider."""

    timestamp: float = Field(..., description="Unix epoch timestamp in seconds.")
    iso_timestamp: str
    vehicle_id: str = "none"
    source_type: SourceType = SourceType.SIMULATED
    source_label: str = "Simulated Provider"
    scenario: Optional[str] = None
    connection_state: ConnectionState = ConnectionState.CONNECTED
    data_freshness_s: float = 0.0
    sensors: Dict[str, SensorReading]
    dtcs: List[DiagnosticCode] = Field(default_factory=list)
    notes: List[str] = Field(default_factory=list)


class TemperatureTrend(BaseModel):
    metric: str
    label: str
    unit: str = "°C"
    current_value: Optional[float] = None
    delta_recent: Optional[float] = None
    direction: str = "unavailable"  # rising, falling, stable, unavailable
    sample_count: int = 0


class ThresholdStatus(BaseModel):
    metric: str
    label: str
    value: Optional[float] = None
    unit: str
    status: Severity = Severity.NORMAL
    threshold_note: str
    is_provisional: bool = True
    sustained_samples: int = 0
    required_samples: int = 1
    message: str


class HealthSummary(BaseModel):
    operating_status: str
    overall_severity: Severity = Severity.NORMAL
    status_detail: str
    temperature_trends: List[TemperatureTrend] = Field(default_factory=list)
    threshold_checks: List[ThresholdStatus] = Field(default_factory=list)
    dtcs: List[DiagnosticCode] = Field(default_factory=list)
    available_sensor_count: int = 0
    supported_sensor_count: int = 0
    total_sensor_count: int = 0
    availability_ratio_pct: float = 0.0
    missing_sensors: List[str] = Field(default_factory=list)
    unsupported_sensors: List[str] = Field(default_factory=list)
    attention_items: List[str] = Field(default_factory=list)
    disclaimer: str = (
        "Thresholds shown are provisional reference values unless marked otherwise. "
        "Single readings are never used to diagnose failed components."
    )


class RpmBandStats(BaseModel):
    label: str
    min_rpm: float
    max_rpm: Optional[float]
    seconds: float = 0.0
    percentage: float = 0.0


class SessionStats(BaseModel):
    active: bool = False
    started_at: Optional[str] = None
    vehicle_label: str = "No vehicle connected"
    session_duration_s: float = 0.0
    valid_samples: int = 0
    missing_samples: int = 0
    interrupted_seconds: float = 0.0
    estimated_distance_km: Optional[float] = None
    avg_speed_kmh: Optional[float] = None
    max_speed_kmh: Optional[float] = None
    avg_rpm: Optional[float] = None
    max_rpm: Optional[float] = None
    idle_duration_s: float = 0.0
    rpm_bands: List[RpmBandStats] = Field(default_factory=list)
    estimated_fuel_used_l: Optional[float] = None
    fuel_estimate_note: str = "Insufficient data to estimate fuel used."
    estimates_disclaimer: str = (
        "Distance and fuel values are in-memory estimates derived from sampled readings "
        "and exclude missing samples and connection interruptions."
    )


class InsightItem(BaseModel):
    id: str
    category: str  # thermal, rpm, fuel, electrical, fault, connection, availability, identity, summary
    severity: Severity = Severity.INFO
    title: str
    message: str
    source: str = "deterministic_rules"


class InsightsPayload(BaseModel):
    generated_at: str
    engine: str = "local_deterministic_rules"
    external_ai_enabled: bool = False
    consent_required: bool = True
    items: List[InsightItem] = Field(default_factory=list)


class ChartPoint(BaseModel):
    t: float
    iso: str
    speed_kmh: Optional[float] = None
    rpm: Optional[float] = None
    coolant_temp_c: Optional[float] = None
    engine_load_pct: Optional[float] = None
    fuel_consumption_l_per_100km: Optional[float] = None


class ScenarioInfo(BaseModel):
    id: str
    name: str
    description: str
    category: str


class ProviderStatus(BaseModel):
    provider_id: str
    provider_name: str
    source_type: SourceType
    running: bool
    connection_state: ConnectionState
    vehicle_id: Optional[str] = None
    scenario: Optional[str] = None
    scenario_name: Optional[str] = None
    sample_interval_s: float = 1.0
    stale_after_s: float = 3.5
    last_updated_iso: Optional[str] = None
    data_freshness_s: Optional[float] = None
    read_only: bool = True
    imported_frames_count: int = 0
    last_session_reset_reason: Optional[str] = None


class DashboardSnapshot(BaseModel):
    """Complete state snapshot pushed over WebSocket / returned by REST API."""

    provider: ProviderStatus
    vehicle: VehicleProfile
    manual_vehicle_details: ManualVehicleDetails = Field(default_factory=ManualVehicleDetails)
    frame: Optional[TelemetryFrame] = None
    health: HealthSummary
    session: SessionStats
    insights: InsightsPayload
    buffer_size: int = 0
    buffer_capacity: int = 360
    recent_points: List[ChartPoint] = Field(default_factory=list)
