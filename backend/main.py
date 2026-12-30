"""FastAPI backend for the multi-brand Vehicle Health Dashboard.

Runs entirely in memory with no database, no cloud services, and no persistent storage.
Supports multiple vehicle profiles, explicit identification provenance, optional
user-provided details (in-memory only), capability-gated sensors, and automatic
session reset whenever the connected vehicle changes.
"""

from __future__ import annotations

import asyncio
import logging
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from fastapi import FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from backend.health import HealthEvaluator
from backend.insights import InsightsEngine
from backend.models import (
    ConnectionState,
    DashboardSnapshot,
    IdentitySource,
    ManualVehicleDetails,
    ProviderStatus,
    ScenarioId,
    ScenarioInfo,
    SimulatedVehicleInfo,
    TelemetryFrame,
    VehicleField,
    VehicleProfile,
)
from backend.providers.base import VehicleDataProvider
from backend.providers.importer import ImportedSampleProvider
from backend.providers.simulator import SCENARIO_MAP, SimulatorProvider
from backend.session import RollingBuffer, SessionTracker

logger = logging.getLogger("vehicle_dashboard")

PROJECT_ROOT = Path(__file__).resolve().parent.parent
FRONTEND_DIR = PROJECT_ROOT / "frontend"

SAMPLE_INTERVAL_S = 1.0
STALE_AFTER_S = 3.5
BUFFER_CAPACITY = 360  # Holds 6 minutes at 1 Hz (covers 5-minute chart window + margin)


class ScenarioRequest(BaseModel):
    scenario: str = Field(..., description="Scenario identifier for simulation mode.")


class VehicleSelectRequest(BaseModel):
    vehicle_id: str = Field(..., description="Simulated vehicle profile identifier.")


class ProviderSelectRequest(BaseModel):
    provider: str = Field(..., description="Provider id: 'simulator' or 'importer'.")
    vehicle_id: Optional[str] = Field(default=None, description="Optional simulated vehicle profile to activate.")


class ImportSamplesRequest(BaseModel):
    frames: List[Dict[str, Any]] = Field(..., description="List of telemetry sample objects held in memory only.")
    vehicle: Optional[Dict[str, Any]] = Field(default=None, description="Optional vehicle identity metadata.")
    start_immediately: bool = True


def _clean_opt(val: Optional[str]) -> Optional[str]:
    if val is None:
        return None
    s = str(val).strip()
    return s if s else None


def _merge_field(base: VehicleField, manual_val: Optional[str]) -> VehicleField:
    """Apply optional user-provided fallback ONLY when the provider did not supply a value.

    Never invents or overwrites reliable provider-reported values.
    """
    if base.value is not None and base.source != IdentitySource.UNAVAILABLE:
        return base
    cleaned = _clean_opt(manual_val)
    if cleaned:
        return VehicleField(
            key=base.key,
            label=base.label,
            value=cleaned,
            source=IdentitySource.USER_PROVIDED,
            reliable=False,
            fallback_text=base.fallback_text,
            note="User-provided (in-memory only; not verified by vehicle data provider).",
        )
    return base


class DashboardRuntime:
    """In-memory coordinator separating vehicle providers from API/UI presentation."""

    def __init__(
        self,
        *,
        sample_interval_s: float = SAMPLE_INTERVAL_S,
        stale_after_s: float = STALE_AFTER_S,
        buffer_capacity: int = BUFFER_CAPACITY,
    ) -> None:
        self.sample_interval_s = sample_interval_s
        self.stale_after_s = stale_after_s

        self.simulator = SimulatorProvider(
            initial_vehicle="sim_toyota_corolla",
            initial_scenario=ScenarioId.CITY_DRIVING.value,
        )
        self.importer = ImportedSampleProvider(max_frames=buffer_capacity)
        self._providers: Dict[str, VehicleDataProvider] = {
            self.simulator.provider_id: self.simulator,
            self.importer.provider_id: self.importer,
        }
        self._active_provider: VehicleDataProvider = self.simulator

        self.buffer = RollingBuffer(maxlen=buffer_capacity)
        self.session = SessionTracker(max_gap_seconds=stale_after_s, stale_after_seconds=stale_after_s)
        self.health = HealthEvaluator()
        self.insights = InsightsEngine()

        self._manual_details = ManualVehicleDetails()
        self._active_vehicle_key: Optional[str] = None
        self._last_session_reset_reason: Optional[str] = None
        self._last_frame: Optional[TelemetryFrame] = None
        self._clients: Set[WebSocket] = set()
        self._lock = asyncio.Lock()

    @property
    def active_provider(self) -> VehicleDataProvider:
        return self._active_provider

    def _compute_vehicle_key(self, raw_profile: VehicleProfile) -> Optional[str]:
        if not raw_profile.connected:
            return None
        vin_part = raw_profile.vin.value or ""
        return f"{self._active_provider.provider_id}:{raw_profile.profile_id}:{vin_part}"

    def _clear_session_state(self, reason: str) -> None:
        self.buffer.clear()
        self.session.reset()
        self.health.reset()
        self._last_frame = None
        self._last_session_reset_reason = reason

    def _check_vehicle_change(self, raw_profile: VehicleProfile) -> None:
        new_key = self._compute_vehicle_key(raw_profile)
        if new_key is None:
            return
        if self._active_vehicle_key is not None and new_key != self._active_vehicle_key:
            self._clear_session_state(f"Vehicle changed to {raw_profile.display_name} — session statistics reset.")
            if self._active_provider.is_running():
                self.session.start_if_needed(time.time())
        self._active_vehicle_key = new_key

    def _effective_vehicle_profile(self, raw_profile: VehicleProfile) -> VehicleProfile:
        m = self._manual_details
        vin_f = _merge_field(raw_profile.vin, m.vin)
        make_f = _merge_field(raw_profile.manufacturer, m.manufacturer)
        model_f = _merge_field(raw_profile.model, m.model)
        year_f = _merge_field(raw_profile.year, m.year)
        eng_f = _merge_field(raw_profile.engine, m.engine)
        var_f = _merge_field(raw_profile.variant, m.variant)

        fields = [vin_f, make_f, model_f, year_f, eng_f, var_f]
        has_user = any(f.source == IdentitySource.USER_PROVIDED for f in fields) or bool(_clean_opt(m.notes))
        complete = all(bool(f.value) for f in fields)

        if not raw_profile.connected:
            display = "No vehicle connected"
        elif make_f.value and model_f.value:
            display = f"{year_f.value + ' ' if year_f.value else ''}{make_f.value} {model_f.value}".strip()
        elif make_f.value:
            display = make_f.value
        else:
            display = "Unknown Vehicle"

        return raw_profile.model_copy(
            update={
                "display_name": display,
                "vin": vin_f,
                "manufacturer": make_f,
                "model": model_f,
                "year": year_f,
                "engine": eng_f,
                "variant": var_f,
                "has_user_provided_fields": has_user,
                "identity_complete": complete,
                "user_notes": _clean_opt(m.notes),
            }
        )

    def start(self, provider_id: Optional[str] = None, vehicle_id: Optional[str] = None) -> None:
        if provider_id is not None:
            if provider_id not in self._providers:
                raise ValueError(f"Unknown provider '{provider_id}'.")
            if self._active_provider is not self._providers[provider_id]:
                self._active_provider.disconnect()
                self._active_provider = self._providers[provider_id]

        if vehicle_id is not None and isinstance(self._active_provider, SimulatorProvider):
            self._active_provider.set_vehicle(vehicle_id)

        self._active_provider.connect()
        raw_profile = self._active_provider.get_vehicle_profile()
        self._check_vehicle_change(raw_profile)
        self.session.start_if_needed(time.time())

    def stop(self) -> None:
        self._active_provider.disconnect()
        # Keep manual details in memory, clear last frame so UI reflects "No vehicle connected"
        self._last_frame = None
        self._active_vehicle_key = None
        self.buffer.clear()
        self.session.reset()
        self.health.reset()
        self._last_session_reset_reason = None

    def reset_session(self) -> None:
        self._clear_session_state("Session reset by user.")
        self._active_provider.reset()
        if self._active_provider.is_running():
            self.session.start_if_needed(time.time())

    def set_vehicle(self, vehicle_id: str) -> None:
        if not isinstance(self._active_provider, SimulatorProvider):
            self._active_provider.disconnect()
            self._active_provider = self.simulator
        prev_key = self._active_vehicle_key
        self.simulator.set_vehicle(vehicle_id)
        if not self.simulator.is_running():
            self.simulator.connect()
        raw_profile = self.simulator.get_vehicle_profile()
        new_key = self._compute_vehicle_key(raw_profile)
        if prev_key != new_key:
            self._clear_session_state(f"Vehicle changed to {raw_profile.display_name} — session statistics reset.")
            self._active_vehicle_key = new_key
        self.session.start_if_needed(time.time())

    def set_scenario(self, scenario_id: str) -> None:
        if not isinstance(self._active_provider, SimulatorProvider):
            self._active_provider.disconnect()
            self._active_provider = self.simulator
        self.simulator.set_scenario(scenario_id)
        self.health.reset()

    def set_manual_vehicle_details(self, details: ManualVehicleDetails) -> None:
        self._manual_details = ManualVehicleDetails(
            vin=_clean_opt(details.vin),
            manufacturer=_clean_opt(details.manufacturer),
            model=_clean_opt(details.model),
            year=_clean_opt(details.year),
            engine=_clean_opt(details.engine),
            variant=_clean_opt(details.variant),
            notes=_clean_opt(details.notes),
        )

    def clear_manual_vehicle_details(self) -> None:
        self._manual_details = ManualVehicleDetails()

    def load_imported_samples(
        self,
        frames: List[Dict[str, Any]],
        vehicle_meta: Optional[Dict[str, Any]] = None,
        start_immediately: bool = True,
    ) -> int:
        count = self.importer.load_samples(frames, vehicle_meta=vehicle_meta)
        if start_immediately:
            self._active_provider.disconnect()
            self._active_provider = self.importer
            self.importer.connect()
            raw_profile = self.importer.get_vehicle_profile()
            self._clear_session_state(f"Vehicle changed to {raw_profile.display_name} — session statistics reset.")
            self._active_vehicle_key = self._compute_vehicle_key(raw_profile)
            self.session.start_if_needed(time.time())
        return count

    def tick(self, now: Optional[float] = None) -> DashboardSnapshot:
        """Advance telemetry by one read cycle (synchronous for clean unit testing)."""
        ts = time.time() if now is None else float(now)

        if self._active_provider.is_running():
            raw_profile = self._active_provider.get_vehicle_profile()
            self._check_vehicle_change(raw_profile)
            frame = self._active_provider.read_frame(now=ts)
            if frame is not None:
                self._last_frame = frame
                self.buffer.append(frame)
                self.session.record_frame(frame)
            else:
                self.session.record_missing(ts, gap_seconds=self.sample_interval_s)

        return self.build_snapshot(now=ts)

    def build_snapshot(self, now: Optional[float] = None) -> DashboardSnapshot:
        ts = time.time() if now is None else float(now)
        running = self._active_provider.is_running()
        conn_state, freshness = self.session.compute_connection_state(running=running, now=ts)

        if running and self._active_provider.connection_state() == ConnectionState.DISCONNECTED:
            conn_state = ConnectionState.DISCONNECTED

        raw_profile = self._active_provider.get_vehicle_profile()
        vehicle_profile = self._effective_vehicle_profile(raw_profile)

        current_frame: Optional[TelemetryFrame] = None
        if self._last_frame is not None and running:
            current_frame = self._last_frame.model_copy(
                update={
                    "connection_state": conn_state,
                    "data_freshness_s": round(freshness, 1) if freshness is not None else 0.0,
                }
            )

        recent_frames = self.buffer.frames()
        health_summary = self.health.evaluate(
            frame=current_frame,
            recent_frames=recent_frames,
            connection_state=conn_state,
        )
        session_stats = self.session.snapshot(now=ts, vehicle_label=vehicle_profile.display_name)
        insights_payload = self.insights.generate(
            frame=current_frame,
            recent_frames=recent_frames,
            health=health_summary,
            session=session_stats,
            connection_state=conn_state,
            vehicle=vehicle_profile,
        )

        scenario_id = self._active_provider.get_scenario()
        scenario_name = SCENARIO_MAP[scenario_id].name if scenario_id in SCENARIO_MAP else None

        provider_status = ProviderStatus(
            provider_id=self._active_provider.provider_id,
            provider_name=self._active_provider.provider_name,
            source_type=self._active_provider.source_type,
            running=running,
            connection_state=conn_state,
            vehicle_id=self._active_provider.get_vehicle_id() if running else None,
            scenario=scenario_id,
            scenario_name=scenario_name,
            sample_interval_s=self.sample_interval_s,
            stale_after_s=self.stale_after_s,
            last_updated_iso=current_frame.iso_timestamp if current_frame else None,
            data_freshness_s=round(freshness, 1) if freshness is not None else None,
            read_only=True,
            imported_frames_count=self.importer.frame_count,
            last_session_reset_reason=self._last_session_reset_reason,
        )

        recent_points = self.buffer.points_since(window_seconds=305.0, now=ts)

        return DashboardSnapshot(
            provider=provider_status,
            vehicle=vehicle_profile,
            manual_vehicle_details=self._manual_details,
            frame=current_frame,
            health=health_summary,
            session=session_stats,
            insights=insights_payload,
            buffer_size=len(self.buffer),
            buffer_capacity=self.buffer.capacity,
            recent_points=recent_points,
        )

    async def broadcast(self, snapshot: DashboardSnapshot) -> None:
        if not self._clients:
            return
        payload = snapshot.model_dump_json()
        stale_clients: List[WebSocket] = []
        for ws in list(self._clients):
            try:
                await ws.send_text(payload)
            except Exception:
                stale_clients.append(ws)
        for ws in stale_clients:
            self._clients.discard(ws)

    def register_client(self, ws: WebSocket) -> None:
        self._clients.add(ws)

    def unregister_client(self, ws: WebSocket) -> None:
        self._clients.discard(ws)


runtime = DashboardRuntime()


async def _sampler_loop() -> None:
    while True:
        try:
            async with runtime._lock:
                snapshot = runtime.tick()
            await runtime.broadcast(snapshot)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # pragma: no cover
            logger.exception("Error in telemetry sampler loop: %s", exc)
        await asyncio.sleep(runtime.sample_interval_s)


def create_app(*, auto_start_simulation: bool = False) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if auto_start_simulation:
            runtime.start("simulator")
            runtime.tick()
        task = asyncio.create_task(_sampler_loop())
        try:
            yield
        finally:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            runtime.stop()

    app = FastAPI(
        title="Vehicle Health Dashboard",
        version="2.0.0",
        description="Multi-brand, read-only, storage-free local vehicle health dashboard.",
        lifespan=lifespan,
    )

    if FRONTEND_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")

    @app.get("/", include_in_schema=False)
    async def serve_index():
        index_file = FRONTEND_DIR / "index.html"
        if not index_file.exists():
            return JSONResponse({"status": "frontend_missing"}, status_code=404)
        return FileResponse(str(index_file))

    @app.get("/api/health")
    async def api_health() -> Dict[str, Any]:
        return {
            "status": "ok",
            "title": "Vehicle Health Dashboard",
            "storage": "none (in-memory only)",
            "read_only": True,
            "external_ai": False,
        }

    @app.get("/api/state", response_model=DashboardSnapshot)
    async def api_state() -> DashboardSnapshot:
        async with runtime._lock:
            return runtime.build_snapshot()

    @app.get("/api/vehicles", response_model=List[SimulatedVehicleInfo])
    async def api_vehicles() -> List[SimulatedVehicleInfo]:
        return runtime.simulator.list_vehicles()

    @app.get("/api/scenarios", response_model=List[ScenarioInfo])
    async def api_scenarios() -> List[ScenarioInfo]:
        return runtime.simulator.list_scenarios()

    @app.get("/api/history")
    async def api_history(window: int = Query(default=60, ge=10, le=360)):
        async with runtime._lock:
            points = runtime.buffer.points_since(window_seconds=float(window))
            return {"window_seconds": window, "points": [p.model_dump() for p in points]}

    @app.post("/api/control/start", response_model=DashboardSnapshot)
    async def api_start(req: Optional[ProviderSelectRequest] = None) -> DashboardSnapshot:
        provider_id = req.provider if req else None
        vehicle_id = req.vehicle_id if req else None
        try:
            async with runtime._lock:
                runtime.start(provider_id, vehicle_id=vehicle_id)
                snapshot = runtime.tick()
            await runtime.broadcast(snapshot)
            return snapshot
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/control/stop", response_model=DashboardSnapshot)
    async def api_stop() -> DashboardSnapshot:
        async with runtime._lock:
            runtime.stop()
            snapshot = runtime.build_snapshot()
        await runtime.broadcast(snapshot)
        return snapshot

    @app.post("/api/control/reset", response_model=DashboardSnapshot)
    async def api_reset() -> DashboardSnapshot:
        async with runtime._lock:
            runtime.reset_session()
            snapshot = runtime.tick() if runtime.active_provider.is_running() else runtime.build_snapshot()
        await runtime.broadcast(snapshot)
        return snapshot

    @app.post("/api/control/vehicle", response_model=DashboardSnapshot)
    async def api_vehicle(req: VehicleSelectRequest) -> DashboardSnapshot:
        try:
            async with runtime._lock:
                runtime.set_vehicle(req.vehicle_id)
                snapshot = runtime.tick()
            await runtime.broadcast(snapshot)
            return snapshot
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/control/scenario", response_model=DashboardSnapshot)
    async def api_scenario(req: ScenarioRequest) -> DashboardSnapshot:
        try:
            async with runtime._lock:
                runtime.set_scenario(req.scenario)
                snapshot = runtime.tick() if runtime.active_provider.is_running() else runtime.build_snapshot()
            await runtime.broadcast(snapshot)
            return snapshot
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/vehicle/details", response_model=DashboardSnapshot)
    async def api_set_vehicle_details(details: ManualVehicleDetails) -> DashboardSnapshot:
        async with runtime._lock:
            runtime.set_manual_vehicle_details(details)
            snapshot = runtime.build_snapshot()
        await runtime.broadcast(snapshot)
        return snapshot

    @app.delete("/api/vehicle/details", response_model=DashboardSnapshot)
    async def api_clear_vehicle_details() -> DashboardSnapshot:
        async with runtime._lock:
            runtime.clear_manual_vehicle_details()
            snapshot = runtime.build_snapshot()
        await runtime.broadcast(snapshot)
        return snapshot

    @app.post("/api/provider/import", response_model=DashboardSnapshot)
    async def api_import(req: ImportSamplesRequest) -> DashboardSnapshot:
        try:
            async with runtime._lock:
                runtime.load_imported_samples(
                    req.frames,
                    vehicle_meta=req.vehicle,
                    start_immediately=req.start_immediately,
                )
                snapshot = runtime.tick() if req.start_immediately else runtime.build_snapshot()
            await runtime.broadcast(snapshot)
            return snapshot
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.websocket("/ws/telemetry")
    async def ws_telemetry(websocket: WebSocket):
        await websocket.accept()
        runtime.register_client(websocket)
        try:
            async with runtime._lock:
                initial = runtime.build_snapshot()
            await websocket.send_text(initial.model_dump_json())
            while True:
                msg = await websocket.receive_text()
                if msg == "ping":
                    await websocket.send_text('{"type":"pong"}')
        except WebSocketDisconnect:
            pass
        finally:
            runtime.unregister_client(websocket)

    return app


# Start disconnected by default so the dashboard honestly shows "No vehicle connected"
# until a user connects a provider or starts simulation mode with a chosen vehicle profile.
app = create_app(auto_start_simulation=False)
