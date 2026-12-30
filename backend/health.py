"""Vehicle-agnostic health evaluation with provisional thresholds and capability tracking.

Never diagnoses failed components from a single reading. Distinguishes sensors
that are unsupported by the connected provider from temporarily missing readings.
"""

from __future__ import annotations

from typing import Dict, List, Optional

from backend.models import (
    ConnectionState,
    HealthSummary,
    SENSOR_KEYS,
    Severity,
    TelemetryFrame,
    TemperatureTrend,
    ThresholdStatus,
)


class HealthEvaluator:
    """Evaluates operating status, temperature trends, sensor quality, and sustained alerts."""

    # Generic provisional reference thresholds for passenger petrol vehicles.
    COOLANT_ATTENTION_C = 100.0
    COOLANT_WARNING_C = 108.0
    COOLANT_REQUIRED_SAMPLES = 3

    BATTERY_LOW_RUNNING_V = 13.0
    BATTERY_LOW_OFF_V = 11.8
    BATTERY_HIGH_V = 15.0
    BATTERY_REQUIRED_SAMPLES = 3

    INTAKE_WARM_C = 55.0
    INTAKE_REQUIRED_SAMPLES = 4

    RPM_HIGH_PROVISIONAL = 5500.0
    RPM_REQUIRED_SAMPLES = 3

    def __init__(self) -> None:
        self._streaks: Dict[str, int] = {}

    def reset(self) -> None:
        self._streaks.clear()

    def _update_streak(self, key: str, condition: bool) -> int:
        if condition:
            self._streaks[key] = self._streaks.get(key, 0) + 1
        else:
            self._streaks[key] = 0
        return self._streaks[key]

    def _temp_trend(self, frames: List[TelemetryFrame], key: str, label: str) -> TemperatureTrend:
        samples = [
            f.sensors[key].value
            for f in frames[-20:]
            if key in f.sensors and f.sensors[key].available and f.sensors[key].value is not None
        ]
        if not samples:
            return TemperatureTrend(metric=key, label=label, direction="unavailable", sample_count=0)
        current = samples[-1]
        if len(samples) < 3:
            return TemperatureTrend(
                metric=key,
                label=label,
                current_value=round(current, 1),
                delta_recent=0.0,
                direction="stable",
                sample_count=len(samples),
            )
        baseline = sum(samples[: min(5, len(samples))]) / min(5, len(samples))
        recent = sum(samples[-min(5, len(samples)) :]) / min(5, len(samples))
        delta = round(recent - baseline, 1)
        if delta >= 1.2:
            direction = "rising"
        elif delta <= -1.2:
            direction = "falling"
        else:
            direction = "stable"
        return TemperatureTrend(
            metric=key,
            label=label,
            current_value=round(current, 1),
            delta_recent=delta,
            direction=direction,
            sample_count=len(samples),
        )

    def evaluate(
        self,
        frame: Optional[TelemetryFrame],
        recent_frames: List[TelemetryFrame],
        connection_state: ConnectionState,
    ) -> HealthSummary:
        if frame is None:
            status_map = {
                ConnectionState.STOPPED: ("No vehicle connected", "Connect an authorized provider or start simulation mode to view readings."),
                ConnectionState.STALE: ("Data Stale", "No fresh readings received recently. Values may be outdated."),
                ConnectionState.DISCONNECTED: (
                    "Disconnected",
                    "No vehicle data is currently being received. Waiting for connection to resume.",
                ),
                ConnectionState.CONNECTED: ("Waiting for Data", "Connected, waiting for the first telemetry frame."),
            }
            op_status, detail = status_map.get(connection_state, ("Unavailable", "No telemetry available."))
            return HealthSummary(
                operating_status=op_status,
                overall_severity=Severity.INFO if connection_state == ConnectionState.STOPPED else Severity.ATTENTION,
                status_detail=detail,
                available_sensor_count=0,
                supported_sensor_count=0,
                total_sensor_count=len(SENSOR_KEYS),
                missing_sensors=list(SENSOR_KEYS),
            )

        # Availability & capability summary
        available_count = 0
        supported_count = 0
        missing_labels: List[str] = []
        unsupported_labels: List[str] = []
        for key in SENSOR_KEYS:
            reading = frame.sensors.get(key)
            if reading and reading.supported:
                supported_count += 1
                if reading.available and reading.value is not None:
                    available_count += 1
                else:
                    missing_labels.append(reading.label)
            else:
                unsupported_labels.append(reading.label if reading else key)

        total_count = len(SENSOR_KEYS)
        ratio = round((available_count / supported_count) * 100.0, 1) if supported_count else 0.0

        trends = [
            self._temp_trend(recent_frames, "coolant_temp_c", "Coolant Temperature"),
            self._temp_trend(recent_frames, "intake_air_temp_c", "Intake Air Temperature"),
        ]

        def val(k: str) -> Optional[float]:
            r = frame.sensors.get(k)
            return r.value if r and r.available else None

        rpm_val = val("rpm")
        speed_val = val("speed_kmh")
        coolant = val("coolant_temp_c")
        intake = val("intake_air_temp_c")
        battery = val("battery_voltage_v")
        engine_running = rpm_val is not None and rpm_val >= 400.0

        checks: List[ThresholdStatus] = []
        attention_items: List[str] = []

        # 1. Coolant temperature (provisional)
        coolant_warn_streak = self._update_streak(
            "coolant_warn", coolant is not None and coolant >= self.COOLANT_WARNING_C
        )
        coolant_att_streak = self._update_streak(
            "coolant_att", coolant is not None and coolant >= self.COOLANT_ATTENTION_C
        )
        if coolant is None:
            checks.append(
                ThresholdStatus(
                    metric="coolant_temp_c",
                    label="Coolant Temperature",
                    value=None,
                    unit="°C",
                    status=Severity.INFO,
                    threshold_note=f"Provisional normal ceiling: < {self.COOLANT_ATTENTION_C:.0f} °C",
                    required_samples=self.COOLANT_REQUIRED_SAMPLES,
                    message="Not available.",
                )
            )
        elif coolant_warn_streak >= self.COOLANT_REQUIRED_SAMPLES:
            msg = f"Sustained high coolant temperature (≥ {self.COOLANT_WARNING_C:.0f} °C for {coolant_warn_streak} samples)."
            attention_items.append(msg)
            checks.append(
                ThresholdStatus(
                    metric="coolant_temp_c",
                    label="Coolant Temperature",
                    value=coolant,
                    unit="°C",
                    status=Severity.WARNING,
                    threshold_note=f"Provisional warning threshold: ≥ {self.COOLANT_WARNING_C:.0f} °C",
                    sustained_samples=coolant_warn_streak,
                    required_samples=self.COOLANT_REQUIRED_SAMPLES,
                    message=msg,
                )
            )
        elif coolant_att_streak >= self.COOLANT_REQUIRED_SAMPLES:
            msg = (
                f"Coolant temperature has stayed above {self.COOLANT_ATTENTION_C:.0f} °C "
                f"for {coolant_att_streak} samples. Continue monitoring."
            )
            attention_items.append(msg)
            checks.append(
                ThresholdStatus(
                    metric="coolant_temp_c",
                    label="Coolant Temperature",
                    value=coolant,
                    unit="°C",
                    status=Severity.ATTENTION,
                    threshold_note=f"Provisional attention threshold: ≥ {self.COOLANT_ATTENTION_C:.0f} °C",
                    sustained_samples=coolant_att_streak,
                    required_samples=self.COOLANT_REQUIRED_SAMPLES,
                    message=msg,
                )
            )
        else:
            checks.append(
                ThresholdStatus(
                    metric="coolant_temp_c",
                    label="Coolant Temperature",
                    value=coolant,
                    unit="°C",
                    status=Severity.NORMAL,
                    threshold_note=f"Provisional reference: < {self.COOLANT_ATTENTION_C:.0f} °C normal",
                    sustained_samples=coolant_att_streak,
                    required_samples=self.COOLANT_REQUIRED_SAMPLES,
                    message="Within provisional normal operating range." if coolant >= 70 else "Warming up / cool state.",
                )
            )

        # 2. Battery / charging voltage (provisional)
        low_limit = self.BATTERY_LOW_RUNNING_V if engine_running else self.BATTERY_LOW_OFF_V
        batt_low_streak = self._update_streak("batt_low", battery is not None and battery < low_limit)
        batt_high_streak = self._update_streak("batt_high", battery is not None and battery > self.BATTERY_HIGH_V)
        if battery is None:
            checks.append(
                ThresholdStatus(
                    metric="battery_voltage_v",
                    label="Battery / Charging Voltage",
                    value=None,
                    unit="V",
                    status=Severity.INFO,
                    threshold_note=f"Provisional range: {low_limit:.1f}–{self.BATTERY_HIGH_V:.1f} V",
                    required_samples=self.BATTERY_REQUIRED_SAMPLES,
                    message="Not available.",
                )
            )
        elif batt_low_streak >= self.BATTERY_REQUIRED_SAMPLES:
            msg = f"Sustained low voltage (< {low_limit:.1f} V for {batt_low_streak} samples)."
            attention_items.append(msg)
            checks.append(
                ThresholdStatus(
                    metric="battery_voltage_v",
                    label="Battery / Charging Voltage",
                    value=battery,
                    unit="V",
                    status=Severity.ATTENTION,
                    threshold_note=f"Provisional low threshold ({'engine running' if engine_running else 'engine off'}): < {low_limit:.1f} V",
                    sustained_samples=batt_low_streak,
                    required_samples=self.BATTERY_REQUIRED_SAMPLES,
                    message=msg,
                )
            )
        elif batt_high_streak >= self.BATTERY_REQUIRED_SAMPLES:
            msg = f"Sustained high charging voltage (> {self.BATTERY_HIGH_V:.1f} V for {batt_high_streak} samples)."
            attention_items.append(msg)
            checks.append(
                ThresholdStatus(
                    metric="battery_voltage_v",
                    label="Battery / Charging Voltage",
                    value=battery,
                    unit="V",
                    status=Severity.WARNING,
                    threshold_note=f"Provisional high threshold: > {self.BATTERY_HIGH_V:.1f} V",
                    sustained_samples=batt_high_streak,
                    required_samples=self.BATTERY_REQUIRED_SAMPLES,
                    message=msg,
                )
            )
        else:
            checks.append(
                ThresholdStatus(
                    metric="battery_voltage_v",
                    label="Battery / Charging Voltage",
                    value=battery,
                    unit="V",
                    status=Severity.NORMAL,
                    threshold_note=f"Provisional range: {low_limit:.1f}–{self.BATTERY_HIGH_V:.1f} V",
                    sustained_samples=max(batt_low_streak, batt_high_streak),
                    required_samples=self.BATTERY_REQUIRED_SAMPLES,
                    message="Within provisional expected voltage range.",
                )
            )

        # 3. Intake air temperature (only if supported or available)
        intake_reading = frame.sensors.get("intake_air_temp_c")
        intake_supported = bool(intake_reading and intake_reading.supported)
        intake_streak = self._update_streak("intake_high", intake is not None and intake >= self.INTAKE_WARM_C)
        if not intake_supported:
            checks.append(
                ThresholdStatus(
                    metric="intake_air_temp_c",
                    label="Intake Air Temperature",
                    value=None,
                    unit="°C",
                    status=Severity.INFO,
                    threshold_note="Not reported by current vehicle/provider",
                    required_samples=self.INTAKE_REQUIRED_SAMPLES,
                    message="Not supported by provider.",
                )
            )
        elif intake is None:
            checks.append(
                ThresholdStatus(
                    metric="intake_air_temp_c",
                    label="Intake Air Temperature",
                    value=None,
                    unit="°C",
                    status=Severity.INFO,
                    threshold_note=f"Provisional note threshold: ≥ {self.INTAKE_WARM_C:.0f} °C",
                    required_samples=self.INTAKE_REQUIRED_SAMPLES,
                    message="Not available.",
                )
            )
        elif intake_streak >= self.INTAKE_REQUIRED_SAMPLES:
            msg = f"Sustained warm intake air (≥ {self.INTAKE_WARM_C:.0f} °C for {intake_streak} samples)."
            attention_items.append(msg)
            checks.append(
                ThresholdStatus(
                    metric="intake_air_temp_c",
                    label="Intake Air Temperature",
                    value=intake,
                    unit="°C",
                    status=Severity.ATTENTION,
                    threshold_note=f"Provisional threshold: ≥ {self.INTAKE_WARM_C:.0f} °C",
                    sustained_samples=intake_streak,
                    required_samples=self.INTAKE_REQUIRED_SAMPLES,
                    message=msg,
                )
            )
        else:
            checks.append(
                ThresholdStatus(
                    metric="intake_air_temp_c",
                    label="Intake Air Temperature",
                    value=intake,
                    unit="°C",
                    status=Severity.NORMAL,
                    threshold_note=f"Provisional threshold: < {self.INTAKE_WARM_C:.0f} °C",
                    sustained_samples=intake_streak,
                    required_samples=self.INTAKE_REQUIRED_SAMPLES,
                    message="Typical intake air temperature.",
                )
            )

        # 4. Sustained high RPM (provisional)
        rpm_streak = self._update_streak("rpm_high", rpm_val is not None and rpm_val >= self.RPM_HIGH_PROVISIONAL)
        if rpm_val is None:
            checks.append(
                ThresholdStatus(
                    metric="rpm",
                    label="Engine Speed",
                    value=None,
                    unit="RPM",
                    status=Severity.INFO,
                    threshold_note=f"Provisional high-RPM note: ≥ {self.RPM_HIGH_PROVISIONAL:.0f} RPM",
                    required_samples=self.RPM_REQUIRED_SAMPLES,
                    message="Not available.",
                )
            )
        elif rpm_streak >= self.RPM_REQUIRED_SAMPLES:
            msg = f"Sustained high RPM (≥ {self.RPM_HIGH_PROVISIONAL:.0f} RPM for {rpm_streak} samples)."
            attention_items.append(msg)
            checks.append(
                ThresholdStatus(
                    metric="rpm",
                    label="Engine Speed",
                    value=rpm_val,
                    unit="RPM",
                    status=Severity.ATTENTION,
                    threshold_note=f"Provisional high-RPM note: ≥ {self.RPM_HIGH_PROVISIONAL:.0f} RPM",
                    sustained_samples=rpm_streak,
                    required_samples=self.RPM_REQUIRED_SAMPLES,
                    message=msg,
                )
            )
        else:
            checks.append(
                ThresholdStatus(
                    metric="rpm",
                    label="Engine Speed",
                    value=rpm_val,
                    unit="RPM",
                    status=Severity.NORMAL,
                    threshold_note=f"Provisional high-RPM note: ≥ {self.RPM_HIGH_PROVISIONAL:.0f} RPM",
                    sustained_samples=rpm_streak,
                    required_samples=self.RPM_REQUIRED_SAMPLES,
                    message="Normal operating RPM.",
                )
            )

        if connection_state == ConnectionState.STALE:
            attention_items.append("Telemetry data is stale — waiting for fresh readings.")
        elif connection_state == ConnectionState.DISCONNECTED:
            attention_items.append("Connection interrupted — live updates are paused until signal resumes.")

        if connection_state == ConnectionState.DISCONNECTED:
            operating_status = "Connection Lost"
            status_detail = "Showing last received values while waiting to reconnect."
        elif connection_state == ConnectionState.STALE:
            operating_status = "Stale Readings"
            status_detail = "Readings have exceeded the expected freshness window."
        elif not engine_running and (speed_val is None or speed_val < 1.0):
            operating_status = "Engine Off"
            status_detail = "Vehicle is stationary with the engine stopped."
        elif speed_val is not None and speed_val < 1.0 and engine_running:
            operating_status = "Idling"
            status_detail = "Engine is running while stationary."
        elif speed_val is not None and speed_val >= 80.0:
            operating_status = "Highway Cruising"
            status_detail = "Sustained higher-speed driving detected."
        else:
            operating_status = "Driving"
            status_detail = "Engine running with active vehicle movement."

        overall = Severity.NORMAL
        has_warning_dtc = any(d.severity == Severity.WARNING for d in frame.dtcs)
        has_attention_dtc = any(d.severity == Severity.ATTENTION for d in frame.dtcs)
        if has_warning_dtc or any(c.status == Severity.WARNING for c in checks):
            overall = Severity.WARNING
        elif (
            has_attention_dtc
            or any(c.status == Severity.ATTENTION for c in checks)
            or connection_state in (ConnectionState.STALE, ConnectionState.DISCONNECTED)
        ):
            overall = Severity.ATTENTION

        if frame.dtcs:
            attention_items.append(
                f"{len(frame.dtcs)} diagnostic code(s) reported. Review descriptions with a qualified technician."
            )

        return HealthSummary(
            operating_status=operating_status,
            overall_severity=overall,
            status_detail=status_detail,
            temperature_trends=trends,
            threshold_checks=checks,
            dtcs=list(frame.dtcs),
            available_sensor_count=available_count,
            supported_sensor_count=supported_count,
            total_sensor_count=total_count,
            availability_ratio_pct=ratio,
            missing_sensors=missing_labels,
            unsupported_sensors=unsupported_labels,
            attention_items=attention_items,
        )
