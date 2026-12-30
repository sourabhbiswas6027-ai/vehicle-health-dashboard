"""Local deterministic insights engine with optional pluggable AI explanation module.

All default insights are computed 100% locally with zero external network requests.
Vehicle-agnostic: reflects only the active vehicle profile and reported capabilities.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime, timezone
from typing import List, Optional

from backend.models import (
    ConnectionState,
    HealthSummary,
    InsightItem,
    InsightsPayload,
    SessionStats,
    Severity,
    TelemetryFrame,
    VehicleProfile,
)


class OptionalAIExplainer(ABC):
    """Separate extension point for optional future AI explanations.

    Implementations MUST check `user_consent_granted` before sending any data
    to an external service.
    """

    enabled: bool = False

    @abstractmethod
    def explain(
        self,
        insights: List[InsightItem],
        *,
        user_consent_granted: bool = False,
    ) -> Optional[str]:
        """Return an optional plain-language elaboration, or None when disabled."""


class DisabledAIExplainer(OptionalAIExplainer):
    """Default no-op explainer guaranteeing no external calls or paid AI dependencies."""

    enabled: bool = False

    def explain(
        self,
        insights: List[InsightItem],
        *,
        user_consent_granted: bool = False,
    ) -> Optional[str]:
        return None


class InsightsEngine:
    """Generates plain-language, rule-based summaries from in-memory telemetry."""

    def __init__(self, ai_explainer: Optional[OptionalAIExplainer] = None) -> None:
        self._ai_explainer = ai_explainer or DisabledAIExplainer()

    def generate(
        self,
        frame: Optional[TelemetryFrame],
        recent_frames: List[TelemetryFrame],
        health: HealthSummary,
        session: SessionStats,
        connection_state: ConnectionState,
        vehicle: Optional[VehicleProfile] = None,
    ) -> InsightsPayload:
        now_iso = datetime.now(tz=timezone.utc).isoformat()
        items: List[InsightItem] = []

        if connection_state == ConnectionState.STOPPED and frame is None:
            items.append(
                InsightItem(
                    id="standby",
                    category="summary",
                    severity=Severity.INFO,
                    title="No vehicle connected",
                    message=(
                        "Start simulation mode with any vehicle profile or connect an authorized read-only "
                        "vehicle data provider to begin monitoring. No data is stored on disk."
                    ),
                )
            )
            return InsightsPayload(
                generated_at=now_iso,
                external_ai_enabled=self._ai_explainer.enabled,
                items=items,
            )

        if vehicle and vehicle.connected and not vehicle.identity_complete:
            items.append(
                InsightItem(
                    id="vehicle_identity_incomplete",
                    category="identity",
                    severity=Severity.INFO,
                    title="Vehicle identification incomplete",
                    message=(
                        "One or more identification fields (VIN, manufacturer, model, year, engine, or variant) "
                        "were not reliably reported by the provider and are shown as Unknown / Not available. "
                        "You may optionally enter them manually as user-provided details."
                    ),
                )
            )

        if connection_state == ConnectionState.DISCONNECTED:
            items.append(
                InsightItem(
                    id="connection_lost",
                    category="connection",
                    severity=Severity.ATTENTION,
                    title="Live data interrupted",
                    message=(
                        "No fresh telemetry frames are arriving right now. "
                        "Session distance and fuel estimates automatically pause during interruptions."
                    ),
                )
            )
        elif connection_state == ConnectionState.STALE:
            items.append(
                InsightItem(
                    id="connection_stale",
                    category="connection",
                    severity=Severity.ATTENTION,
                    title="Telemetry is stale",
                    message=(
                        "The latest reading is older than expected. Check the data source or wait "
                        "for the next update before interpreting live gauges."
                    ),
                )
            )

        if health.dtcs:
            codes = ", ".join(d.code for d in health.dtcs)
            items.append(
                InsightItem(
                    id="dtc_reported",
                    category="fault",
                    severity=Severity.WARNING if any(d.severity == Severity.WARNING for d in health.dtcs) else Severity.ATTENTION,
                    title="Diagnostic code reported",
                    message=(
                        f"Code(s) reported: {codes}. Review plain-language descriptions in the Vehicle Health "
                        "panel and consult a qualified technician. Single readings do not confirm a failed part."
                    ),
                )
            )

        coolant_vals = [
            f.sensors["coolant_temp_c"].value
            for f in recent_frames[-20:]
            if "coolant_temp_c" in f.sensors
            and f.sensors["coolant_temp_c"].available
            and f.sensors["coolant_temp_c"].value is not None
        ]
        if len(coolant_vals) >= 4:
            span = max(coolant_vals) - min(coolant_vals)
            latest_c = coolant_vals[-1]
            if latest_c >= 100.0:
                items.append(
                    InsightItem(
                        id="coolant_elevated",
                        category="thermal",
                        severity=Severity.ATTENTION,
                        title="Elevated coolant temperature",
                        message=(
                            f"Recent coolant temperature is {latest_c:.1f} °C (above the provisional 100 °C reference). "
                            "Watch the temperature trend over the next few minutes."
                        ),
                    )
                )
            elif coolant_vals[-1] - coolant_vals[0] <= -2.0:
                items.append(
                    InsightItem(
                        id="coolant_cooling",
                        category="thermal",
                        severity=Severity.INFO,
                        title="Coolant temperature decreasing",
                        message=(
                            f"Engine coolant has cooled by {abs(coolant_vals[-1] - coolant_vals[0]):.1f} °C "
                            f"over recent samples (currently {latest_c:.1f} °C)."
                        ),
                    )
                )
            elif span <= 3.0:
                items.append(
                    InsightItem(
                        id="coolant_stable",
                        category="thermal",
                        severity=Severity.NORMAL,
                        title="Coolant temperature stable",
                        message=(
                            f"Engine coolant temperature has remained steady near {latest_c:.1f} °C "
                            f"(variation {span:.1f} °C across recent readings)."
                        ),
                    )
                )
            else:
                items.append(
                    InsightItem(
                        id="coolant_varying",
                        category="thermal",
                        severity=Severity.INFO,
                        title="Coolant temperature changing",
                        message=(
                            f"Coolant temperature varied by {span:.1f} °C recently and is currently "
                            f"{latest_c:.1f} °C."
                        ),
                    )
                )

        rpm_vals = [
            f.sensors["rpm"].value
            for f in recent_frames[-10:]
            if "rpm" in f.sensors and f.sensors["rpm"].available and f.sensors["rpm"].value is not None
        ]
        if len(rpm_vals) >= 4:
            delta_rpm = rpm_vals[-1] - rpm_vals[0]
            peak_rpm = max(rpm_vals)
            if delta_rpm >= 700:
                items.append(
                    InsightItem(
                        id="rpm_rising",
                        category="rpm",
                        severity=Severity.INFO,
                        title="RPM increased during acceleration",
                        message=(
                            f"Engine RPM rose by roughly {delta_rpm:.0f} RPM over the latest window, "
                            f"reaching {peak_rpm:.0f} RPM."
                        ),
                    )
                )
            elif peak_rpm >= 4500:
                items.append(
                    InsightItem(
                        id="rpm_high_peak",
                        category="rpm",
                        severity=Severity.INFO,
                        title="Higher RPM band used recently",
                        message=(
                            f"Engine speed briefly reached {peak_rpm:.0f} RPM. Sustained high RPM "
                            "increases fuel use and thermal load."
                        ),
                    )
                )
            elif peak_rpm < 950 and min(rpm_vals) >= 600:
                items.append(
                    InsightItem(
                        id="rpm_idle",
                        category="rpm",
                        severity=Severity.NORMAL,
                        title="Steady idle RPM",
                        message=f"Engine speed has remained near idle (~{rpm_vals[-1]:.0f} RPM).",
                    )
                )

        if health.missing_sensors:
            shown = ", ".join(health.missing_sensors[:4])
            more = f" (+{len(health.missing_sensors) - 4} more)" if len(health.missing_sensors) > 4 else ""
            items.append(
                InsightItem(
                    id="missing_sensors",
                    category="availability",
                    severity=Severity.INFO,
                    title="Some supported readings are unavailable",
                    message=(
                        f"{len(health.missing_sensors)} supported sensor(s) currently have no reading: {shown}{more}. "
                        "Unavailable metrics are left blank rather than guessed."
                    ),
                )
            )

        if session.session_duration_s >= 30 and session.idle_duration_s / session.session_duration_s >= 0.4:
            idle_pct = (session.idle_duration_s / session.session_duration_s) * 100.0
            items.append(
                InsightItem(
                    id="idle_share",
                    category="fuel",
                    severity=Severity.INFO,
                    title="Notable idle time in session",
                    message=(
                        f"About {idle_pct:.0f}% of the current session has been spent idling "
                        f"({session.idle_duration_s:.0f} s)."
                    ),
                )
            )

        if frame and frame.source_type.value == "simulated":
            label = vehicle.display_name if vehicle and vehicle.connected else "simulated vehicle"
            items.append(
                InsightItem(
                    id="simulated_mode",
                    category="summary",
                    severity=Severity.INFO,
                    title="Running in simulation mode",
                    message=(
                        f"Insights reflect simulated readings for {label}. "
                        "No vehicle is connected and no data is saved to disk or sent externally."
                    ),
                )
            )

        if not items:
            items.append(
                InsightItem(
                    id="all_normal",
                    category="summary",
                    severity=Severity.NORMAL,
                    title="No unusual trends detected",
                    message="Available readings appear steady within provisional reference limits.",
                )
            )

        return InsightsPayload(
            generated_at=now_iso,
            external_ai_enabled=self._ai_explainer.enabled,
            items=items,
        )
