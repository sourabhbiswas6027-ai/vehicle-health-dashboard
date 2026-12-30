"""In-memory imported sample readings provider with optional vehicle metadata.

Accepts validated JSON frame lists uploaded directly via API and plays them back
in memory without writing anything to disk. Never guesses missing vehicle details
or unsupported sensors.
"""

from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set

from backend.models import (
    ConnectionState,
    DiagnosticCode,
    IdentitySource,
    SENSOR_KEYS,
    SensorQuality,
    SensorReading,
    SourceType,
    TelemetryFrame,
    VehicleField,
    VehicleProfile,
)
from backend.providers.base import SENSOR_METADATA, VehicleDataProvider


def _imp_field(key: str, label: str, val: Any, fallback: str) -> VehicleField:
    text = str(val).strip() if val is not None else ""
    if not text:
        return VehicleField(
            key=key,
            label=label,
            value=None,
            source=IdentitySource.UNAVAILABLE,
            reliable=False,
            fallback_text=fallback,
            note="Not present in imported sample metadata.",
        )
    return VehicleField(
        key=key,
        label=label,
        value=text,
        source=IdentitySource.PROVIDER_REPORTED,
        reliable=True,
        fallback_text=fallback,
        note="Provided inside imported sample metadata (in-memory).",
    )


class ImportedSampleProvider(VehicleDataProvider):
    """Plays back user-supplied sample readings stored strictly in memory."""

    provider_id = "importer"
    provider_name = "Imported Sample Readings"
    source_type = SourceType.IMPORTED

    def __init__(self, max_frames: int = 360) -> None:
        self._max_frames = max_frames
        self._frames: List[Dict[str, Any]] = []
        self._vehicle_meta: Dict[str, Any] = {}
        self._supported: List[str] = []
        self._profile_id = "imported_custom"
        self._import_seq = 0
        self._cursor = 0
        self._running = False
        self._connection_state = ConnectionState.STOPPED

    @property
    def frame_count(self) -> int:
        return len(self._frames)

    def load_samples(self, raw_frames: List[Dict[str, Any]], vehicle_meta: Optional[Dict[str, Any]] = None) -> int:
        if not raw_frames:
            raise ValueError("Sample list cannot be empty.")
        if len(raw_frames) > self._max_frames:
            raise ValueError(f"Sample list exceeds in-memory limit of {self._max_frames} frames.")
        self._frames = list(raw_frames)
        self._vehicle_meta = dict(vehicle_meta or {})
        self._import_seq += 1
        self._profile_id = f"imported_{self._import_seq}"
        self._cursor = 0

        # Detect which sensor keys are actually present across imported frames
        present: Set[str] = set()
        for raw in self._frames:
            sensors = raw.get("sensors", raw) if isinstance(raw, dict) else {}
            if isinstance(sensors, dict):
                for key in SENSOR_KEYS:
                    entry = sensors.get(key)
                    if isinstance(entry, dict) and entry.get("value") is not None:
                        present.add(key)
                    elif isinstance(entry, (int, float)) and not isinstance(entry, bool):
                        present.add(key)
        self._supported = [k for k in SENSOR_KEYS if k in present]
        return len(self._frames)

    def connect(self) -> None:
        if not self._frames:
            raise ValueError("No sample readings loaded yet.")
        self._running = True
        self._connection_state = ConnectionState.CONNECTED

    def disconnect(self) -> None:
        self._running = False
        self._connection_state = ConnectionState.STOPPED

    def is_running(self) -> bool:
        return self._running

    def connection_state(self) -> ConnectionState:
        return self._connection_state

    def get_vehicle_id(self) -> Optional[str]:
        return self._profile_id if self._frames and self._running else None

    def get_vehicle_profile(self) -> VehicleProfile:
        if not self._running or not self._frames:
            return VehicleProfile(
                profile_id="none",
                connected=False,
                display_name="No vehicle connected",
                source_type=None,
                is_simulated=False,
                supported_sensors=[],
                capability_note="No vehicle data provider connected.",
            )

        meta = self._vehicle_meta
        vin_f = _imp_field("vin", "VIN", meta.get("vin"), "Not available")
        make_f = _imp_field("manufacturer", "Manufacturer", meta.get("manufacturer"), "Unknown")
        model_f = _imp_field("model", "Model", meta.get("model"), "Unknown")
        year_f = _imp_field("year", "Year", meta.get("year"), "Unknown")
        eng_f = _imp_field("engine", "Engine", meta.get("engine"), "Unknown")
        var_f = _imp_field("variant", "Variant", meta.get("variant"), "Unknown")

        complete = all([vin_f.value, make_f.value, model_f.value, year_f.value, eng_f.value, var_f.value])
        if make_f.value and model_f.value:
            display = f"{year_f.value + ' ' if year_f.value else ''}{make_f.value} {model_f.value}".strip()
        elif make_f.value:
            display = make_f.value
        else:
            display = "Imported Sample Vehicle"

        return VehicleProfile(
            profile_id=self._profile_id,
            connected=True,
            display_name=display,
            source_type=SourceType.IMPORTED,
            is_simulated=False,
            identity_complete=complete,
            vin=vin_f,
            manufacturer=make_f,
            model=model_f,
            year=year_f,
            engine=eng_f,
            variant=var_f,
            supported_sensors=list(self._supported),
            capability_note=f"Detected {len(self._supported)} sensor channel(s) present in imported sample frames.",
        )

    def reset(self) -> None:
        self._cursor = 0
        if self._running:
            self._connection_state = ConnectionState.CONNECTED

    def read_frame(self, now: Optional[float] = None) -> Optional[TelemetryFrame]:
        if not self._running or not self._frames:
            return None

        raw = self._frames[self._cursor]
        self._cursor = (self._cursor + 1) % len(self._frames)

        ts = time.time() if now is None else float(now)
        iso = datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()
        raw_sensors = raw.get("sensors", raw) if isinstance(raw, dict) else {}
        supported_set = set(self._supported)

        sensors: Dict[str, SensorReading] = {}
        for key in SENSOR_KEYS:
            meta = SENSOR_METADATA[key]
            is_supported = key in supported_set
            val = raw_sensors.get(key) if isinstance(raw_sensors, dict) else None
            if not is_supported:
                sensors[key] = SensorReading(
                    key=key,
                    label=meta["label"],
                    unit=meta["unit"],
                    value=None,
                    available=False,
                    supported=False,
                    quality=SensorQuality.UNAVAILABLE,
                    reason="Not present in imported sample dataset.",
                )
            elif isinstance(val, dict):
                v = val.get("value")
                available = bool(val.get("available", v is not None)) and v is not None
                sensors[key] = SensorReading(
                    key=key,
                    label=meta["label"],
                    unit=meta["unit"],
                    value=float(v) if available else None,
                    available=available,
                    supported=True,
                    quality=SensorQuality.GOOD if available else SensorQuality.UNAVAILABLE,
                    reason=val.get("reason") or (None if available else "Missing in this imported frame."),
                )
            elif isinstance(val, (int, float)) and not isinstance(val, bool):
                sensors[key] = SensorReading(
                    key=key,
                    label=meta["label"],
                    unit=meta["unit"],
                    value=float(val),
                    available=True,
                    supported=True,
                    quality=SensorQuality.GOOD,
                )
            else:
                sensors[key] = SensorReading(
                    key=key,
                    label=meta["label"],
                    unit=meta["unit"],
                    value=None,
                    available=False,
                    supported=True,
                    quality=SensorQuality.UNAVAILABLE,
                    reason="Missing in this imported frame.",
                )

        dtcs: List[DiagnosticCode] = []
        raw_dtcs = raw.get("dtcs", []) if isinstance(raw, dict) else []
        if isinstance(raw_dtcs, list):
            for entry in raw_dtcs:
                if isinstance(entry, dict) and entry.get("code"):
                    dtcs.append(
                        DiagnosticCode(
                            code=str(entry["code"]),
                            title=str(entry.get("title", f"Reported code {entry['code']}")),
                            description=str(entry.get("description", "Imported diagnostic code entry.")),
                            guidance=str(
                                entry.get(
                                    "guidance",
                                    "Verify this code with a qualified technician.",
                                )
                            ),
                        )
                    )

        return TelemetryFrame(
            timestamp=ts,
            iso_timestamp=iso,
            vehicle_id=self._profile_id,
            source_type=SourceType.IMPORTED,
            source_label="Imported Sample Readings (In-Memory)",
            scenario="imported",
            connection_state=ConnectionState.CONNECTED,
            data_freshness_s=0.0,
            sensors=sensors,
            dtcs=dtcs,
            notes=["Imported sample data playing from memory (not saved to disk)."],
        )
